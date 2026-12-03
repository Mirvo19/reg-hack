from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from db import (
    BASE_DIR,
    atomic_transaction,
    get_connection,
    init_db,
    utc_now_iso,
)

DEFAULT_SEED_PATH = BASE_DIR / "seed_data" / "attendees.json"


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _upsert_team_ignore(conn, team_entry: dict[str, Any], now: str) -> int | None:
    team_code = _clean_text(team_entry.get("team_code"))
    team_name = _clean_text(team_entry.get("team_name"))
    if not team_code or not team_name:
        return None

    raw_id_urls = team_entry.get("id_doc_urls")
    id_urls = [
        _clean_text(u) for u in raw_id_urls if _clean_text(u)
    ] if isinstance(raw_id_urls, list) else []

    conn.execute(
        """
        INSERT OR IGNORE INTO teams (
            team_code, team_name, leader_name, school_or_org,
            contact_phone, contact_email, mentor_name, has_mentor,
            food_note_raw, attachment_url, id_doc_urls,
            registered_at, is_walkin, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (
            team_code,
            team_name,
            _clean_text(team_entry.get("leader_name")),
            _clean_text(team_entry.get("school_or_org")),
            _clean_text(team_entry.get("contact_phone")),
            _clean_text(team_entry.get("contact_email")),
            _clean_text(team_entry.get("mentor_name")),
            1 if team_entry.get("has_mentor") else 0,
            _clean_text(team_entry.get("food_note_raw")),
            _clean_text(team_entry.get("attachment_url")),
            json.dumps(id_urls),
            _clean_text(team_entry.get("registered_at")),
            now,
            now,
        ),
    )
    row = conn.execute(
        "SELECT id FROM teams WHERE team_code = ?",
        (team_code,),
    ).fetchone()
    return int(row["id"]) if row else None


def sync_seed_attendees(
    db_path: str | Path | None = None,
    seed_path: str | Path | None = None,
) -> dict[str, int]:
    """
    Idempotently load seed teams & attendees into SQLite using INSERT OR IGNORE.

    Supports both team-grouped JSON (objects with 'members' lists) and flat
    attendee JSON objects. Existing records matched by team_code, attendee_id,
    or email are left untouched so live check-in state, ID verification flags,
    food preferences, and Voulunteernotes are never overwritten.
    """
    resolved_seed = Path(seed_path) if seed_path else DEFAULT_SEED_PATH
    if not resolved_seed.exists():
        return {"inserted": 0, "skipped": 0, "total": 0}

    with resolved_seed.open("r", encoding="utf-8") as fh:
        records = json.load(fh)

    if not isinstance(records, list):
        raise ValueError(f"Expected a JSON array in {resolved_seed}")

    init_db(db_path)
    conn = get_connection(db_path)
    inserted = 0
    skipped = 0
    now = utc_now_iso()

    try:
        with atomic_transaction(conn):
            for entry in records:
                if not isinstance(entry, dict):
                    skipped += 1
                    continue

                if isinstance(entry.get("members"), list):
                    team_pk = _upsert_team_ignore(conn, entry, now)
                    team_name = _clean_text(entry.get("team_name"))
                    team_school = _clean_text(entry.get("school_or_org"))

                    for member in entry["members"]:
                        if not isinstance(member, dict):
                            skipped += 1
                            continue

                        full_name = _clean_text(member.get("full_name"))
                        email_raw = _clean_text(member.get("email")).lower()
                        email = email_raw or None
                        attendee_id = _clean_text(member.get("attendee_id")) or (email_raw if email_raw else "")

                        if not full_name or not attendee_id:
                            skipped += 1
                            continue

                        role = _clean_text(member.get("role")) or "member"
                        food_pref = _clean_text(member.get("food_preference")) or "Unset"
                        school = _clean_text(member.get("school_or_org")) or team_school
                        notes = _clean_text(member.get("notes"))

                        cursor = conn.execute(
                            """
                            INSERT OR IGNORE INTO attendees (
                                attendee_id, team_id, full_name, role, email,
                                team, school_or_org, food_preference, notes,
                                is_walkin, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                            """,
                            (
                                attendee_id,
                                team_pk,
                                full_name,
                                role,
                                email,
                                team_name,
                                school,
                                food_pref,
                                notes,
                                now,
                                now,
                            ),
                        )
                        if cursor.rowcount > 0:
                            inserted += 1
                        else:
                            skipped += 1
                else:
                    full_name = _clean_text(entry.get("full_name"))
                    email_raw = _clean_text(entry.get("email")).lower()
                    email = email_raw or None
                    attendee_id = _clean_text(entry.get("attendee_id")) or (email_raw if email_raw else "")

                    if not full_name or not attendee_id:
                        skipped += 1
                        continue

                    team_name = _clean_text(entry.get("team"))
                    school_or_org = _clean_text(entry.get("school_or_org"))
                    notes = _clean_text(entry.get("notes"))
                    role = _clean_text(entry.get("role")) or "member"
                    food_pref = _clean_text(entry.get("food_preference")) or "Unset"

                    team_pk = None
                    if team_name:
                        slug = "".join(ch for ch in team_name.upper() if ch.isalnum())[:16] or "TEAM"
                        team_code = f"AUTO-{slug}"
                        team_pk = _upsert_team_ignore(
                            conn,
                            {
                                "team_code": team_code,
                                "team_name": team_name,
                                "leader_name": full_name,
                                "school_or_org": school_or_org,
                            },
                            now,
                        )

                    cursor = conn.execute(
                        """
                        INSERT OR IGNORE INTO attendees (
                            attendee_id, team_id, full_name, role, email,
                            team, school_or_org, food_preference, notes,
                            is_walkin, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            attendee_id,
                            team_pk,
                            full_name,
                            role,
                            email,
                            team_name,
                            school_or_org,
                            food_pref,
                            notes,
                            now,
                            now,
                        ),
                    )
                    if cursor.rowcount > 0:
                        inserted += 1
                    else:
                        skipped += 1

            total_row = conn.execute("SELECT COUNT(*) AS cnt FROM attendees").fetchone()
            total = int(total_row["cnt"]) if total_row else 0
    finally:
        conn.close()

    return {"inserted": inserted, "skipped": skipped, "total": total}


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    stats = sync_seed_attendees()
    print(
        f"Attendee sync complete: {stats['inserted']} inserted, "
        f"{stats['skipped']} skipped (already present/invalid), "
        f"{stats['total']} total in database."
    )


if __name__ == "__main__":
    main()
