from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hmac
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
from functools import wraps
from typing import Any

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

from db import (
    BASE_DIR,
    atomic_transaction,
    get_connection,
    get_database_path,
    init_db,
    run_online_backup,
    utc_now_iso,
)
from import_attendees import DEFAULT_SEED_PATH, sync_seed_attendees

load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "event_config.json"
DEFAULT_ACCENT_COLOR = "#0B57D0"
DEFAULT_FOOD_OPTIONS = ["Unset", "Veg", "Non-Veg", "Vegan", "Other"]
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
SAFE_KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def _contrast_color(hex_color: str) -> str:
    """Return #FFFFFF or #111827 for crisp text contrast over a solid hex color."""
    clean = hex_color.lstrip("#")
    r, g_val, b = (int(clean[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def linearize(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    luminance = 0.2126 * linearize(r) + 0.7152 * linearize(g_val) + 0.0722 * linearize(b)
    return "#111827" if luminance > 0.42 else "#FFFFFF"


def _darken_hex(hex_color: str, factor: float = 0.85) -> str:
    """Slightly darken a 6-digit hex color for hover states without gradients."""
    clean = hex_color.lstrip("#")
    r, g_val, b = (max(0, min(255, int(int(clean[i : i + 2], 16) * factor))) for i in (0, 2, 4))
    return f"#{r:02X}{g_val:02X}{b:02X}"


def load_event_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load and normalize config/event_config.json."""
    resolved = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    raw: dict[str, Any] = {}
    if resolved.exists():
        with resolved.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
            if isinstance(loaded, dict):
                raw = loaded

    accent = str(raw.get("accent_color") or DEFAULT_ACCENT_COLOR).strip()
    if not HEX_COLOR_RE.match(accent):
        accent = DEFAULT_ACCENT_COLOR

    raw_food = raw.get("food_options")
    food_options: list[str] = []
    if isinstance(raw_food, list):
        for opt in raw_food:
            text = str(opt or "").strip()
            if text and text not in food_options:
                food_options.append(text)
    if not food_options:
        food_options = list(DEFAULT_FOOD_OPTIONS)

    raw_items = raw.get("checklist_items")
    checklist_items: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    if isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip().lower()
            label = str(item.get("label") or "").strip()
            item_type = str(item.get("type") or "extra").strip().lower()
            if not key or not label or not SAFE_KEY_RE.match(key) or key in seen_keys:
                continue
            if key == "id_verified":
                item_type = "id"
            elif key == "checked_in":
                item_type = "checkin"
            elif item_type not in ("id", "checkin", "extra"):
                item_type = "extra"
            checklist_items.append({"key": key, "label": label, "type": item_type})
            seen_keys.add(key)

    if "id_verified" not in seen_keys:
        checklist_items.insert(0, {"key": "id_verified", "label": "ID Verified", "type": "id"})
    if "checked_in" not in seen_keys:
        checklist_items.append({"key": "checked_in", "label": "Checked In", "type": "checkin"})

    return {
        "event_name": str(raw.get("event_name") or "Hackathon Check-In").strip(),
        "event_date": str(raw.get("event_date") or "").strip(),
        "accent_color": accent,
        "accent_hover": _darken_hex(accent, 0.86),
        "accent_fg": _contrast_color(accent),
        "food_options": food_options,
        "checklist_items": checklist_items,
    }


def resolve_logo_info() -> dict[str, str | None]:
    """Detect static/assets/logo.svg, logo.png, and brandmark.svg automatically."""
    assets_dir = BASE_DIR / "static" / "assets"
    logo_filename = None
    logo_url = None
    for filename in ("logo.svg", "logo.png"):
        if (assets_dir / filename).is_file():
            logo_filename = filename
            logo_url = url_for("static", filename=f"assets/{filename}")
            break

    brandmark_url = (
        url_for("static", filename="assets/brandmark.svg")
        if (assets_dir / "brandmark.svg").is_file()
        else None
    )
    brandmark_dark_url = (
        url_for("static", filename="assets/brandmark-dark.svg")
        if (assets_dir / "brandmark-dark.svg").is_file()
        else brandmark_url
    )

    return {
        "filename": logo_filename,
        "url": logo_url,
        "favicon_url": logo_url,
        "brandmark_url": brandmark_url,
        "brandmark_dark_url": brandmark_dark_url,
    }


def serialize_attendee(row: sqlite3.Row, extra_keys: list[str]) -> dict[str, Any]:
    """Convert a SQLite attendee row into a JSON-serializable dict."""
    try:
        raw_extra = json.loads(row["extra_flags"] or "{}")
        if not isinstance(raw_extra, dict):
            raw_extra = {}
    except json.JSONDecodeError:
        raw_extra = {}

    normalized_extra: dict[str, dict[str, Any]] = {}
    for key in extra_keys:
        entry = raw_extra.get(key)
        if isinstance(entry, dict):
            normalized_extra[key] = {
                "value": bool(entry.get("value", False)),
                "updated_at": entry.get("updated_at"),
            }
        else:
            normalized_extra[key] = {"value": bool(entry), "updated_at": None}

    return {
        "id": int(row["id"]),
        "attendee_id": row["attendee_id"],
        "team_id": int(row["team_id"]) if row["team_id"] is not None else None,
        "full_name": row["full_name"],
        "role": row["role"] or "member",
        "email": row["email"] or "",
        "team": row["team"] or "",
        "school_or_org": row["school_or_org"] or "",
        "food_preference": row["food_preference"] or "Unset",
        "checked_in": bool(row["checked_in"]),
        "checked_in_at": row["checked_in_at"],
        "id_verified": bool(row["id_verified"]),
        "id_verified_at": row["id_verified_at"],
        "extra_flags": normalized_extra,
        "notes": row["notes"] or "",
        "is_walkin": bool(row["is_walkin"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _summarize_members(members: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute per-team status and food breakdown from serialized member dicts."""
    food_counts: dict[str, int] = {}
    checked_in = 0
    id_verified = 0
    for m in members:
        if m["checked_in"]:
            checked_in += 1
        if m["id_verified"]:
            id_verified += 1
        pref = m.get("food_preference") or "Unset"
        food_counts[pref] = food_counts.get(pref, 0) + 1

    total = len(members)
    return {
        "total": total,
        "checked_in": checked_in,
        "id_verified": id_verified,
        "not_arrived": total - checked_in,
        "missing_id": total - id_verified,
        "food_counts": food_counts,
    }


def serialize_team(row: sqlite3.Row, members: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert a SQLite team row and its members into a JSON-serializable dict."""
    try:
        raw_urls = json.loads(row["id_doc_urls"] or "[]")
        id_doc_urls = [str(u) for u in raw_urls if u] if isinstance(raw_urls, list) else []
    except (json.JSONDecodeError, KeyError, IndexError):
        id_doc_urls = []

    return {
        "id": int(row["id"]),
        "team_code": row["team_code"],
        "team_name": row["team_name"],
        "leader_name": row["leader_name"] or "",
        "school_or_org": row["school_or_org"] or "",
        "contact_phone": row["contact_phone"] or "",
        "contact_email": row["contact_email"] or "",
        "mentor_name": row["mentor_name"] or "",
        "has_mentor": bool(row["has_mentor"]),
        "food_note_raw": row["food_note_raw"] or "",
        "attachment_url": row["attachment_url"] or "",
        "id_doc_urls": id_doc_urls,
        "registered_at": row["registered_at"] or "",
        "is_walkin": bool(row["is_walkin"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "members": members,
        "stats": _summarize_members(members),
    }


def compute_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Compute aggregate live counters directly from SQLite."""
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(CASE WHEN checked_in = 1 THEN 1 ELSE 0 END), 0) AS checked_in,
            COALESCE(SUM(CASE WHEN id_verified = 1 THEN 1 ELSE 0 END), 0) AS id_verified,
            COALESCE(SUM(CASE WHEN checked_in = 0 THEN 1 ELSE 0 END), 0) AS not_arrived,
            COALESCE(SUM(CASE WHEN id_verified = 0 THEN 1 ELSE 0 END), 0) AS missing_id,
            COALESCE(SUM(CASE WHEN LOWER(food_preference) = 'veg' THEN 1 ELSE 0 END), 0) AS veg,
            COALESCE(SUM(CASE WHEN LOWER(food_preference) = 'non-veg' THEN 1 ELSE 0 END), 0) AS non_veg
        FROM attendees
        """
    ).fetchone()
    team_row = conn.execute("SELECT COUNT(*) AS cnt FROM teams").fetchone()
    total_teams = int(team_row["cnt"]) if team_row else 0

    if not row:
        return {
            "total_teams": total_teams,
            "total": 0,
            "checked_in": 0,
            "id_verified": 0,
            "not_arrived": 0,
            "missing_id": 0,
            "veg": 0,
            "non_veg": 0,
        }
    return {
        "total_teams": total_teams,
        "total": int(row["total"]),
        "checked_in": int(row["checked_in"]),
        "id_verified": int(row["id_verified"]),
        "not_arrived": int(row["not_arrived"]),
        "missing_id": int(row["missing_id"]),
        "veg": int(row["veg"]),
        "non_veg": int(row["non_veg"]),
    }


def fetch_all_attendees(conn: sqlite3.Connection, extra_keys: list[str]) -> list[dict[str, Any]]:
    """Fetch all attendees ordered by team then role/name."""
    rows = conn.execute(
        """
        SELECT
            id, attendee_id, team_id, full_name, role, email, team, school_or_org,
            food_preference, checked_in, checked_in_at, id_verified, id_verified_at,
            extra_flags, notes, is_walkin, created_at, updated_at
        FROM attendees
        ORDER BY
            CASE role WHEN 'leader' THEN 0 WHEN 'member' THEN 1 ELSE 2 END,
            full_name COLLATE NOCASE ASC,
            attendee_id ASC
        """
    ).fetchall()
    return [serialize_attendee(row, extra_keys) for row in rows]


def fetch_all_teams(conn: sqlite3.Connection, extra_keys: list[str]) -> list[dict[str, Any]]:
    """Fetch all teams with their serialized member lists."""
    team_rows = conn.execute(
        """
        SELECT
            id, team_code, team_name, leader_name, school_or_org,
            contact_phone, contact_email, mentor_name, has_mentor,
            food_note_raw, attachment_url, id_doc_urls,
            registered_at, is_walkin, created_at, updated_at
        FROM teams
        ORDER BY id ASC
        """
    ).fetchall()

    attendees = fetch_all_attendees(conn, extra_keys)
    by_team: dict[int, list[dict[str, Any]]] = {}
    unassigned: list[dict[str, Any]] = []
    for member in attendees:
        tid = member.get("team_id")
        if tid is not None:
            by_team.setdefault(tid, []).append(member)
        else:
            unassigned.append(member)

    teams = [serialize_team(row, by_team.get(int(row["id"]), [])) for row in team_rows]

    if unassigned:
        now = utc_now_iso()
        teams.append(
            {
                "id": 0,
                "team_code": "UNASSIGNED",
                "team_name": "Individual / Unassigned",
                "leader_name": "",
                "school_or_org": "",
                "contact_phone": "",
                "contact_email": "",
                "mentor_name": "",
                "has_mentor": False,
                "food_note_raw": "",
                "attachment_url": "",
                "id_doc_urls": [],
                "registered_at": "",
                "is_walkin": False,
                "created_at": now,
                "updated_at": now,
                "members": unassigned,
                "stats": _summarize_members(unassigned),
            }
        )
    return teams


def _find_shared_mentor_teams(
    conn: sqlite3.Connection,
    mentor_name: str,
    exclude_team_id: int,
) -> list[dict[str, Any]]:
    """Return other teams that share the same mentor name."""
    norm = mentor_name.strip().lower()
    if not norm:
        return []

    rows = conn.execute(
        """
        SELECT DISTINCT
            t.id AS team_id,
            t.team_name AS team_name,
            COALESCE(a.checked_in, 0) AS checked_in,
            COALESCE(a.id_verified, 0) AS id_verified
        FROM teams t
        LEFT JOIN attendees a
            ON a.team_id = t.id AND a.role = 'mentor' AND LOWER(TRIM(a.full_name)) = ?
        WHERE t.id != ?
          AND (
              LOWER(TRIM(t.mentor_name)) = ?
              OR a.id IS NOT NULL
          )
        ORDER BY t.id ASC
        """,
        (norm, exclude_team_id, norm),
    ).fetchall()
    return [
        {
            "team_id": int(r["team_id"]),
            "team_name": r["team_name"],
            "checked_in": bool(r["checked_in"]),
            "id_verified": bool(r["id_verified"]),
        }
        for r in rows
    ]


def fetch_single_team(
    conn: sqlite3.Connection,
    team_id: int,
    extra_keys: list[str],
) -> dict[str, Any] | None:
    """Fetch a single team and its ordered member list."""
    row = conn.execute(
        """
        SELECT
            id, team_code, team_name, leader_name, school_or_org,
            contact_phone, contact_email, mentor_name, has_mentor,
            food_note_raw, attachment_url, id_doc_urls,
            registered_at, is_walkin, created_at, updated_at
        FROM teams
        WHERE id = ?
        """,
        (team_id,),
    ).fetchone()
    if row is None:
        return None

    member_rows = conn.execute(
        """
        SELECT
            id, attendee_id, team_id, full_name, role, email, team, school_or_org,
            food_preference, checked_in, checked_in_at, id_verified, id_verified_at,
            extra_flags, notes, is_walkin, created_at, updated_at
        FROM attendees
        WHERE team_id = ?
        ORDER BY
            CASE role WHEN 'leader' THEN 0 WHEN 'member' THEN 1 ELSE 2 END,
            id ASC
        """,
        (team_id,),
    ).fetchall()
    members = [serialize_attendee(m, extra_keys) for m in member_rows]
    for m in members:
        if m.get("role") == "mentor":
            m["other_mentor_teams"] = _find_shared_mentor_teams(conn, m["full_name"], team_id)
        else:
            m["other_mentor_teams"] = []

    team_dict = serialize_team(row, members)
    team_dict["other_mentor_teams"] = _find_shared_mentor_teams(
        conn, team_dict["mentor_name"], team_id
    )
    return team_dict


def _next_walkin_id(conn: sqlite3.Connection) -> str:
    """Generate the next unique WALKIN-XXX identifier inside an active transaction."""
    rows = conn.execute(
        "SELECT attendee_id FROM attendees WHERE attendee_id LIKE 'WALKIN-%'"
    ).fetchall()
    max_num = 0
    for row in rows:
        suffix = str(row["attendee_id"]).replace("WALKIN-", "", 1)
        if suffix.isdigit():
            max_num = max(max_num, int(suffix))
    candidate = max_num + 1
    while True:
        code = f"WALKIN-{candidate:03d}"
        exists = conn.execute(
            "SELECT 1 FROM attendees WHERE attendee_id = ?", (code,)
        ).fetchone()
        if not exists:
            return code
        candidate += 1


def _next_walkin_team_code(conn: sqlite3.Connection) -> str:
    """Generate the next unique WALKIN-T-XXX team code inside an active transaction."""
    rows = conn.execute(
        "SELECT team_code FROM teams WHERE team_code LIKE 'WALKIN-T-%'"
    ).fetchall()
    max_num = 0
    for row in rows:
        suffix = str(row["team_code"]).replace("WALKIN-T-", "", 1)
        if suffix.isdigit():
            max_num = max(max_num, int(suffix))
    candidate = max_num + 1
    while True:
        code = f"WALKIN-T-{candidate:03d}"
        exists = conn.execute(
            "SELECT 1 FROM teams WHERE team_code = ?", (code,)
        ).fetchone()
        if not exists:
            return code
        candidate += 1


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    flask_app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    secret_key = os.environ.get("SECRET_KEY", "").strip()
    if not secret_key and not (test_config and test_config.get("SECRET_KEY")):
        logger.warning("SECRET_KEY is not set; using an ephemeral key for this process.")
        secret_key = secrets.token_hex(32)

    flask_app.config.update(
        SECRET_KEY=secret_key,
        STAFF_PASSWORD=os.environ.get("STAFF_PASSWORD", ""),
        DATABASE_PATH=str(get_database_path()),
        EVENT_CONFIG_PATH=str(DEFAULT_CONFIG_PATH),
        SEED_DATA_PATH=str(DEFAULT_SEED_PATH),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    )

    if test_config:
        flask_app.config.update(test_config)

    db_path = get_database_path(flask_app.config["DATABASE_PATH"])
    flask_app.config["DATABASE_PATH"] = str(db_path)

    init_db(db_path)
    sync_seed_attendees(db_path=db_path, seed_path=flask_app.config["SEED_DATA_PATH"])

    def get_db() -> sqlite3.Connection:
        if "db_conn" not in g:
            g.db_conn = get_connection(flask_app.config["DATABASE_PATH"])
        return g.db_conn

    @flask_app.teardown_appcontext
    def close_db(_exc: BaseException | None = None) -> None:
        conn = g.pop("db_conn", None)
        if conn is not None:
            conn.close()

    def get_event_config() -> dict[str, Any]:
        return load_event_config(flask_app.config["EVENT_CONFIG_PATH"])

    def get_extra_keys(config: dict[str, Any]) -> list[str]:
        return [
            item["key"]
            for item in config["checklist_items"]
            if item["key"] not in ("id_verified", "checked_in")
        ]

    @flask_app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "event_config": get_event_config(),
            "logo_info": resolve_logo_info(),
        }

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if session.get("staff_authenticated") is True:
                return view(*args, **kwargs)
            if request.path.startswith("/api/"):
                return jsonify({"error": "Session expired or unauthorized. Please log in again."}), 401
            return redirect(url_for("login"))

        return wrapped

    @flask_app.get("/health")
    def health():
        return jsonify({"status": "ok"}), 200

    @flask_app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("staff_authenticated") is True:
            return redirect(url_for("index"))

        configured_password = str(flask_app.config.get("STAFF_PASSWORD") or "")
        password_missing = len(configured_password) == 0
        error: str | None = None

        if request.method == "POST":
            submitted = request.form.get("password", "")
            if password_missing:
                error = "Voulunteerpassword is not configured. Set STAFF_PASSWORD in .env on the server."
            elif submitted and hmac.compare_digest(submitted, configured_password):
                session.clear()
                session["staff_authenticated"] = True
                session.permanent = True
                return redirect(url_for("index"))
            else:
                error = "Invalid Voulunteerpassword. Please try again."

        return render_template(
            "login.html",
            error=error,
            password_missing=password_missing,
        )

    @flask_app.post("/logout")
    @login_required
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @flask_app.get("/")
    @login_required
    def index():
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        teams = fetch_all_teams(conn, extra_keys)
        stats = compute_stats(conn)
        return render_template(
            "index.html",
            teams=teams,
            stats=stats,
            checklist_items=config["checklist_items"],
            food_options=config["food_options"],
        )

    @flask_app.get("/teams/<int:team_id>")
    @login_required
    def team_detail(team_id: int):
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        team = fetch_single_team(conn, team_id, extra_keys)
        if team is None:
            abort(404)
        stats = compute_stats(conn)
        return render_template(
            "team.html",
            team=team,
            stats=stats,
            checklist_items=config["checklist_items"],
            food_options=config["food_options"],
        )

    @flask_app.get("/api/teams")
    @login_required
    def api_list_teams():
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        return jsonify(
            {
                "teams": fetch_all_teams(conn, extra_keys),
                "stats": compute_stats(conn),
            }
        )

    @flask_app.get("/api/teams/<int:team_id>")
    @login_required
    def api_get_team(team_id: int):
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        team = fetch_single_team(conn, team_id, extra_keys)
        if team is None:
            return jsonify({"error": "Team not found."}), 404
        return jsonify({"team": team, "stats": compute_stats(conn)})

    @flask_app.post("/api/teams/<int:team_id>/rename")
    @login_required
    def api_rename_team(team_id: int):
        payload = request.get_json(silent=True) or {}
        team_name = str(payload.get("team_name") or "").strip()
        if not team_name:
            return jsonify({"error": "Team name cannot be empty."}), 400
        if len(team_name) > 120:
            return jsonify({"error": "Team name must be 120 characters or fewer."}), 400

        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        now = utc_now_iso()

        with atomic_transaction(conn):
            existing = conn.execute("SELECT id FROM teams WHERE id = ?", (team_id,)).fetchone()
            if existing is None:
                return jsonify({"error": "Team not found."}), 404

            conn.execute(
                "UPDATE teams SET team_name = ?, updated_at = ? WHERE id = ?",
                (team_name, now, team_id),
            )
            conn.execute(
                "UPDATE attendees SET team = ?, updated_at = ? WHERE team_id = ?",
                (team_name, now, team_id),
            )

        updated_team = fetch_single_team(conn, team_id, extra_keys)
        return jsonify({"team": updated_team, "stats": compute_stats(conn)})

    @flask_app.post("/api/teams/<int:team_id>/members")
    @login_required
    def api_add_team_member(team_id: int):
        payload = request.get_json(silent=True) or {}
        full_name = str(payload.get("full_name") or "").strip()
        if not full_name:
            return jsonify({"error": "Member name is required."}), 400
        if len(full_name) > 160:
            return jsonify({"error": "Member name is too long."}), 400

        config = get_event_config()
        extra_keys = get_extra_keys(config)
        food_options = config["food_options"]
        food_pref = str(payload.get("food_preference") or "Unset").strip()
        if food_pref not in food_options:
            return jsonify({"error": f"Invalid food preference: {food_pref}"}), 400

        role = str(payload.get("role") or "member").strip().lower()
        if role not in ("leader", "member", "mentor"):
            role = "member"

        email_raw = str(payload.get("email") or "").strip().lower()
        email = email_raw or None
        notes = str(payload.get("notes") or "").strip()[:1000]
        id_verified = bool(payload.get("id_verified", False))
        checked_in = bool(payload.get("checked_in", False))
        now = utc_now_iso()

        conn = get_db()
        try:
            with atomic_transaction(conn):
                team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
                if team_row is None:
                    return jsonify({"error": "Team not found."}), 404

                if email is not None:
                    dup = conn.execute(
                        "SELECT id, full_name FROM attendees WHERE email = ?",
                        (email,),
                    ).fetchone()
                    if dup is not None:
                        return (
                            jsonify(
                                {
                                    "error": f"Email '{email}' already belongs to {dup['full_name']}."
                                }
                            ),
                            409,
                        )

                member_id = _next_walkin_id(conn)
                cursor = conn.execute(
                    """
                    INSERT INTO attendees (
                        attendee_id, team_id, full_name, role, email,
                        team, school_or_org, food_preference,
                        checked_in, checked_in_at, id_verified, id_verified_at,
                        extra_flags, notes, is_walkin, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, 1, ?, ?)
                    """,
                    (
                        member_id,
                        team_id,
                        full_name,
                        role,
                        email,
                        team_row["team_name"],
                        team_row["school_or_org"],
                        food_pref,
                        1 if checked_in else 0,
                        now if checked_in else None,
                        1 if id_verified else 0,
                        now if id_verified else None,
                        notes,
                        now,
                        now,
                    ),
                )
                new_row = conn.execute(
                    "SELECT * FROM attendees WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
                stats = compute_stats(conn)
        except sqlite3.IntegrityError:
            return jsonify({"error": "Duplicate attendee ID or email."}), 409

        team_data = fetch_single_team(conn, team_id, extra_keys)
        return (
            jsonify(
                {
                    "attendee": serialize_attendee(new_row, extra_keys),
                    "team": team_data,
                    "stats": stats,
                }
            ),
            201,
        )

    @flask_app.post("/api/teams/walkin")
    @login_required
    def api_add_walkin_team():
        payload = request.get_json(silent=True) or {}
        team_name = str(payload.get("team_name") or "").strip()
        leader_name = str(payload.get("leader_name") or "").strip()
        school_or_org = str(payload.get("school_or_org") or "").strip()[:160]
        raw_members = payload.get("members")

        if not leader_name and not team_name:
            return jsonify({"error": "Team name or member name is required."}), 400
        if not team_name:
            team_name = f"Team {leader_name}"
        if not leader_name:
            leader_name = team_name

        config = get_event_config()
        extra_keys = get_extra_keys(config)
        food_options = config["food_options"]
        default_food = str(payload.get("food_preference") or "Unset").strip()
        if default_food not in food_options:
            default_food = "Unset"

        id_verified = bool(payload.get("id_verified", False))
        checked_in = bool(payload.get("checked_in", False))
        notes = str(payload.get("notes") or "").strip()[:1000]

        member_names: list[str] = []
        if isinstance(raw_members, list):
            for entry in raw_members:
                name = str(entry or "").strip()
                if name and name not in member_names:
                    member_names.append(name)
        elif isinstance(raw_members, str) and raw_members.strip():
            for part in raw_members.split(","):
                name = part.strip()
                if name and name not in member_names:
                    member_names.append(name)

        if not member_names:
            member_names = [leader_name]

        now = utc_now_iso()
        conn = get_db()
        with atomic_transaction(conn):
            team_code = _next_walkin_team_code(conn)
            team_cur = conn.execute(
                """
                INSERT INTO teams (
                    team_code, team_name, leader_name, school_or_org,
                    mentor_name, has_mentor, food_note_raw, attachment_url,
                    registered_at, is_walkin, created_at, updated_at
                ) VALUES (?, ?, ?, ?, '', 0, ?, '', ?, 1, ?, ?)
                """,
                (
                    team_code,
                    team_name[:120],
                    leader_name[:160],
                    school_or_org,
                    f"Walk-in ({default_food})" if default_food != "Unset" else "Walk-in",
                    now,
                    now,
                    now,
                ),
            )
            team_id = int(team_cur.lastrowid)

            for idx, m_name in enumerate(member_names):
                member_id = _next_walkin_id(conn)
                conn.execute(
                    """
                    INSERT INTO attendees (
                        attendee_id, team_id, full_name, role, email,
                        team, school_or_org, food_preference,
                        checked_in, checked_in_at, id_verified, id_verified_at,
                        extra_flags, notes, is_walkin, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, '{}', ?, 1, ?, ?)
                    """,
                    (
                        member_id,
                        team_id,
                        m_name[:160],
                        "leader" if idx == 0 else "member",
                        team_name[:120],
                        school_or_org,
                        default_food,
                        1 if checked_in else 0,
                        now if checked_in else None,
                        1 if id_verified else 0,
                        now if id_verified else None,
                        notes if idx == 0 else "",
                        now,
                        now,
                    ),
                )

            stats = compute_stats(conn)

        team_data = fetch_single_team(conn, team_id, extra_keys)
        return jsonify({"team": team_data, "stats": stats}), 201

    @flask_app.get("/api/attendees")
    @login_required
    def api_list_attendees():
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        return jsonify(
            {
                "attendees": fetch_all_attendees(conn, extra_keys),
                "stats": compute_stats(conn),
            }
        )

    @flask_app.post("/api/attendees/<int:row_id>/toggle")
    @login_required
    def api_toggle_flag(row_id: int):
        payload = request.get_json(silent=True) or {}
        flag_key = str(payload.get("flag") or "").strip().lower()

        config = get_event_config()
        allowed_keys = {item["key"] for item in config["checklist_items"]}
        if flag_key not in allowed_keys:
            return jsonify({"error": f"Unknown checklist flag: {flag_key}"}), 400

        extra_keys = get_extra_keys(config)
        conn = get_db()
        now = utc_now_iso()

        with atomic_transaction(conn):
            row = conn.execute(
                "SELECT * FROM attendees WHERE id = ?",
                (row_id,),
            ).fetchone()
            if row is None:
                return jsonify({"error": "Attendee not found."}), 404

            requested_value = payload.get("value")
            if flag_key == "checked_in":
                new_val = (not bool(row["checked_in"])) if requested_value is None else bool(requested_value)
                timestamp = now if new_val else None
                conn.execute(
                    """
                    UPDATE attendees
                    SET checked_in = ?, checked_in_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (1 if new_val else 0, timestamp, now, row_id),
                )
            elif flag_key == "id_verified":
                new_val = (not bool(row["id_verified"])) if requested_value is None else bool(requested_value)
                timestamp = now if new_val else None
                conn.execute(
                    """
                    UPDATE attendees
                    SET id_verified = ?, id_verified_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (1 if new_val else 0, timestamp, now, row_id),
                )
            else:
                try:
                    extra_dict = json.loads(row["extra_flags"] or "{}")
                    if not isinstance(extra_dict, dict):
                        extra_dict = {}
                except json.JSONDecodeError:
                    extra_dict = {}

                current_entry = extra_dict.get(flag_key)
                current_bool = (
                    bool(current_entry.get("value", False))
                    if isinstance(current_entry, dict)
                    else bool(current_entry)
                )
                new_val = (not current_bool) if requested_value is None else bool(requested_value)
                extra_dict[flag_key] = {
                    "value": new_val,
                    "updated_at": now if new_val else None,
                }
                conn.execute(
                    """
                    UPDATE attendees
                    SET extra_flags = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(extra_dict), now, row_id),
                )

            updated_row = conn.execute("SELECT * FROM attendees WHERE id = ?", (row_id,)).fetchone()
            stats = compute_stats(conn)

        team_data = (
            fetch_single_team(conn, int(updated_row["team_id"]), extra_keys)
            if updated_row["team_id"] is not None
            else None
        )
        return jsonify(
            {
                "attendee": serialize_attendee(updated_row, extra_keys),
                "team_stats": team_data["stats"] if team_data else None,
                "stats": stats,
            }
        )

    @flask_app.post("/api/attendees/<int:row_id>/food")
    @login_required
    def api_update_food(row_id: int):
        payload = request.get_json(silent=True) or {}
        food_pref = str(payload.get("food_preference") or "").strip()

        config = get_event_config()
        if food_pref not in config["food_options"]:
            return jsonify({"error": f"Invalid food preference: {food_pref}"}), 400

        extra_keys = get_extra_keys(config)
        conn = get_db()
        now = utc_now_iso()

        with atomic_transaction(conn):
            row = conn.execute("SELECT id, team_id FROM attendees WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return jsonify({"error": "Attendee not found."}), 404

            conn.execute(
                "UPDATE attendees SET food_preference = ?, updated_at = ? WHERE id = ?",
                (food_pref, now, row_id),
            )
            updated_row = conn.execute("SELECT * FROM attendees WHERE id = ?", (row_id,)).fetchone()
            stats = compute_stats(conn)

        team_data = (
            fetch_single_team(conn, int(updated_row["team_id"]), extra_keys)
            if updated_row["team_id"] is not None
            else None
        )
        return jsonify(
            {
                "attendee": serialize_attendee(updated_row, extra_keys),
                "team_stats": team_data["stats"] if team_data else None,
                "stats": stats,
            }
        )

    @flask_app.post("/api/attendees/<int:row_id>/note")
    @login_required
    def api_update_note(row_id: int):
        payload = request.get_json(silent=True) or {}
        notes = str(payload.get("notes") or "").strip()
        if len(notes) > 1000:
            return jsonify({"error": "Note must be 1000 characters or fewer."}), 400

        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()
        now = utc_now_iso()

        with atomic_transaction(conn):
            row = conn.execute("SELECT id FROM attendees WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return jsonify({"error": "Attendee not found."}), 404

            conn.execute(
                "UPDATE attendees SET notes = ?, updated_at = ? WHERE id = ?",
                (notes, now, row_id),
            )
            updated_row = conn.execute("SELECT * FROM attendees WHERE id = ?", (row_id,)).fetchone()
            stats = compute_stats(conn)

        return jsonify(
            {
                "attendee": serialize_attendee(updated_row, extra_keys),
                "stats": stats,
            }
        )

    @flask_app.post("/api/attendees/walkin")
    @login_required
    def api_add_walkin():
        payload = request.get_json(silent=True) or {}
        full_name = str(payload.get("full_name") or "").strip()
        if not full_name:
            return jsonify({"error": "Full name is required."}), 400
        if len(full_name) > 160:
            return jsonify({"error": "Full name is too long."}), 400

        config = get_event_config()
        extra_keys = get_extra_keys(config)
        food_pref = str(payload.get("food_preference") or "Unset").strip()
        if food_pref not in config["food_options"]:
            food_pref = "Unset"

        email_raw = str(payload.get("email") or "").strip().lower()
        email = email_raw or None
        team_name = str(payload.get("team") or "").strip()[:120]
        school_or_org = str(payload.get("school_or_org") or "").strip()[:160]
        notes = str(payload.get("notes") or "").strip()[:1000]
        id_verified = bool(payload.get("id_verified", False))
        checked_in = bool(payload.get("checked_in", False))
        raw_extra = payload.get("extra_flags") if isinstance(payload.get("extra_flags"), dict) else {}
        now = utc_now_iso()

        extra_flags_payload: dict[str, dict[str, Any]] = {}
        for key in extra_keys:
            val = bool(raw_extra.get(key, False))
            extra_flags_payload[key] = {"value": val, "updated_at": now if val else None}

        conn = get_db()
        try:
            with atomic_transaction(conn):
                if email is not None:
                    existing = conn.execute(
                        "SELECT id, full_name FROM attendees WHERE email = ?",
                        (email,),
                    ).fetchone()
                    if existing is not None:
                        return (
                            jsonify(
                                {
                                    "error": f"An attendee with email '{email}' already exists ({existing['full_name']})."
                                }
                            ),
                            409,
                        )

                team_id = payload.get("team_id")
                resolved_team_id: int | None = None
                if team_id is not None:
                    t_row = conn.execute("SELECT id, team_name FROM teams WHERE id = ?", (team_id,)).fetchone()
                    if t_row:
                        resolved_team_id = int(t_row["id"])
                        team_name = t_row["team_name"]
                elif team_name:
                    t_row = conn.execute(
                        "SELECT id FROM teams WHERE team_name = ? COLLATE NOCASE",
                        (team_name,),
                    ).fetchone()
                    if t_row:
                        resolved_team_id = int(t_row["id"])
                    else:
                        t_code = _next_walkin_team_code(conn)
                        t_cur = conn.execute(
                            """
                            INSERT INTO teams (
                                team_code, team_name, leader_name, school_or_org,
                                is_walkin, registered_at, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                            """,
                            (t_code, team_name, full_name, school_or_org, now, now, now),
                        )
                        resolved_team_id = int(t_cur.lastrowid)

                walkin_id = _next_walkin_id(conn)
                cursor = conn.execute(
                    """
                    INSERT INTO attendees (
                        attendee_id, team_id, full_name, role, email, team, school_or_org,
                        food_preference, checked_in, checked_in_at, id_verified, id_verified_at,
                        extra_flags, notes, is_walkin, created_at, updated_at
                    ) VALUES (?, ?, ?, 'member', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        walkin_id,
                        resolved_team_id,
                        full_name,
                        email,
                        team_name,
                        school_or_org,
                        food_pref,
                        1 if checked_in else 0,
                        now if checked_in else None,
                        1 if id_verified else 0,
                        now if id_verified else None,
                        json.dumps(extra_flags_payload),
                        notes,
                        now,
                        now,
                    ),
                )
                new_row = conn.execute(
                    "SELECT * FROM attendees WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
                stats = compute_stats(conn)
        except sqlite3.IntegrityError:
            return jsonify({"error": "Duplicate attendee ID or email."}), 409

        return (
            jsonify(
                {
                    "attendee": serialize_attendee(new_row, extra_keys),
                    "stats": stats,
                }
            ),
            201,
        )

    @flask_app.get("/export/csv")
    @login_required
    def export_csv():
        config = get_event_config()
        extra_keys = get_extra_keys(config)
        conn = get_db()

        rows = conn.execute(
            """
            SELECT
                a.*,
                t.team_code AS joined_team_code,
                t.team_name AS joined_team_name,
                t.food_note_raw AS joined_food_note
            FROM attendees a
            LEFT JOIN teams t ON a.team_id = t.id
            ORDER BY COALESCE(t.id, 999999) ASC, a.id ASC
            """
        ).fetchall()

        output = io.StringIO()
        writer = csv.writer(output)
        headers = [
            "team_code",
            "team_name",
            "attendee_id",
            "full_name",
            "role",
            "email",
            "school_or_org",
            "food_preference",
            "team_food_note",
            "id_verified",
            "id_verified_at",
            "checked_in",
            "checked_in_at",
        ]
        for key in extra_keys:
            headers.extend([key, f"{key}_at"])
        headers.extend(["notes", "is_walkin", "created_at", "updated_at"])
        writer.writerow(headers)

        for row in rows:
            item = serialize_attendee(row, extra_keys)
            csv_row = [
                row["joined_team_code"] or "",
                row["joined_team_name"] or item["team"],
                item["attendee_id"],
                item["full_name"],
                item["role"],
                item["email"],
                item["school_or_org"],
                item["food_preference"],
                row["joined_food_note"] or "",
                "yes" if item["id_verified"] else "no",
                item["id_verified_at"] or "",
                "yes" if item["checked_in"] else "no",
                item["checked_in_at"] or "",
            ]
            for key in extra_keys:
                flag_info = item["extra_flags"].get(key, {})
                csv_row.append("yes" if flag_info.get("value") else "no")
                csv_row.append(flag_info.get("updated_at") or "")
            csv_row.extend(
                [
                    item["notes"],
                    "yes" if item["is_walkin"] else "no",
                    item["created_at"],
                    item["updated_at"],
                ]
            )
            writer.writerow(csv_row)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
        return Response(
            csv_bytes,
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="checkin-export-{stamp}.csv"',
                "Cache-Control": "no-store",
            },
        )

    @flask_app.get("/export/backup")
    @login_required
    def export_backup():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        tmp_fd, tmp_name = tempfile.mkstemp(prefix="checkin-backup-", suffix=".db")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)

        try:
            run_online_backup(tmp_path, db_path=flask_app.config["DATABASE_PATH"])
            data = tmp_path.read_bytes()
        finally:
            tmp_path.unlink(missing_ok=True)

        return send_file(
            io.BytesIO(data),
            mimetype="application/x-sqlite3",
            as_attachment=True,
            download_name=f"checkin-backup-{stamp}.db",
            max_age=0,
        )

    return flask_app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
