from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import sqlite3
import tempfile

import pytest

from app import create_app
from backup_db import create_timestamped_backup
from db import get_connection
from import_attendees import sync_seed_attendees


@pytest.fixture()
def app_ctx(tmp_path: Path):
    db_path = tmp_path / "checkin.db"
    config_path = tmp_path / "event_config.json"
    seed_path = tmp_path / "attendees.json"

    config_path.write_text(
        json.dumps(
            {
                "event_name": "TestHack",
                "event_date": "2026-12-12",
                "accent_color": "#0B57D0",
                "food_options": ["Unset", "Veg", "Non-Veg", "Vegan", "Other"],
                "checklist_items": [
                    {"key": "id_verified", "label": "ID Verified", "type": "id"},
                    {"key": "checked_in", "label": "Checked In", "type": "checkin"},
                    {"key": "badge_given", "label": "Badge Given", "type": "extra"},
                ],
            }
        ),
        encoding="utf-8",
    )

    seed_path.write_text(
        json.dumps(
            [
                {
                    "team_code": "TEAM-001",
                    "team_name": "Team Alpha",
                    "leader_name": "Alice Tester",
                    "school_or_org": "State U",
                    "has_mentor": True,
                    "mentor_name": "Dr. Mentor",
                    "food_note_raw": "1 veg, 1 non-veg",
                    "attachment_url": "https://example.com/doc",
                    "members": [
                        {
                            "attendee_id": "T-001",
                            "full_name": "Alice Tester",
                            "role": "leader",
                            "food_preference": "Unset",
                            "notes": "Initial note",
                        },
                        {
                            "attendee_id": "T-002",
                            "full_name": "Bob Builder",
                            "role": "member",
                            "food_preference": "Non-Veg",
                            "notes": "",
                        },
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "STAFF_PASSWORD": "test-pin-123",
            "DATABASE_PATH": str(db_path),
            "EVENT_CONFIG_PATH": str(config_path),
            "SEED_DATA_PATH": str(seed_path),
        }
    )

    return {
        "app": app,
        "client": app.test_client(),
        "db_path": db_path,
        "seed_path": seed_path,
        "tmp_path": tmp_path,
    }


def _login(client, password: str = "test-pin-123"):
    return client.post("/login", data={"password": password}, follow_redirects=False)


def test_sqlite_pragmas_applied(app_ctx):
    conn = get_connection(app_ctx["db_path"])
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    finally:
        conn.close()

    assert str(journal_mode).lower() == "wal"
    assert int(synchronous) == 2
    assert int(busy_timeout) == 5000
    assert int(foreign_keys) == 1


def test_auth_gate_blocks_unauthenticated_access(app_ctx):
    client = app_ctx["client"]

    assert client.get("/").status_code == 302
    assert client.get("/teams/1").status_code == 302
    assert client.get("/export/csv").status_code == 302
    assert client.get("/export/backup").status_code == 302
    assert client.get("/api/teams").status_code == 401
    assert client.post("/api/attendees/1/food", json={"food_preference": "Veg"}).status_code == 401

    bad_login = _login(client, "wrong-password")
    assert bad_login.status_code == 200
    assert b"Invalid Voulunteerpassword" in bad_login.data

    good_login = _login(client, "test-pin-123")
    assert good_login.status_code == 302
    assert client.get("/").status_code == 200
    assert client.get("/teams/1").status_code == 200


def test_blank_staff_password_fails_closed(tmp_path: Path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "STAFF_PASSWORD": "",
            "DATABASE_PATH": str(tmp_path / "empty.db"),
            "SEED_DATA_PATH": str(tmp_path / "missing.json"),
        }
    )
    client = app.test_client()
    resp = client.post("/login", data={"password": ""})
    assert resp.status_code == 200
    assert b"STAFF_PASSWORD" in resp.data
    assert client.get("/").status_code == 302


def test_team_screen_food_toggle_note_and_idempotent_reimport(app_ctx):
    client = app_ctx["client"]
    _login(client)

    teams_resp = client.get("/api/teams").get_json()
    assert teams_resp["stats"]["total_teams"] == 1
    assert teams_resp["stats"]["total"] == 2
    team = teams_resp["teams"][0]
    alice = next(m for m in team["members"] if m["attendee_id"] == "T-001")

    # Rename team
    rename_resp = client.post(
        f"/api/teams/{team['id']}/rename",
        json={"team_name": "Alpha Renamed"},
    )
    assert rename_resp.status_code == 200
    assert rename_resp.get_json()["team"]["team_name"] == "Alpha Renamed"

    # Update food preference dropdown
    food_resp = client.post(
        f"/api/attendees/{alice['id']}/food",
        json={"food_preference": "Veg"},
    )
    assert food_resp.status_code == 200
    assert food_resp.get_json()["attendee"]["food_preference"] == "Veg"
    assert food_resp.get_json()["stats"]["veg"] == 1
    assert food_resp.get_json()["stats"]["non_veg"] == 1

    # Invalid food option returns 400
    bad_food = client.post(
        f"/api/attendees/{alice['id']}/food",
        json={"food_preference": "Pizza"},
    )
    assert bad_food.status_code == 400

    # Toggle individual member flags
    t1 = client.post(
        f"/api/attendees/{alice['id']}/toggle",
        json={"flag": "checked_in", "value": True},
    )
    assert t1.status_code == 200
    assert t1.get_json()["attendee"]["checked_in"] is True
    assert t1.get_json()["team_stats"]["checked_in"] == 1

    t2 = client.post(
        f"/api/attendees/{alice['id']}/toggle",
        json={"flag": "id_verified", "value": True},
    )
    assert t2.status_code == 200
    assert t2.get_json()["attendee"]["id_verified"] is True

    # Add note
    note_resp = client.post(
        f"/api/attendees/{alice['id']}/note",
        json={"notes": "Verified via student portal"},
    )
    assert note_resp.status_code == 200
    assert note_resp.get_json()["attendee"]["notes"] == "Verified via student portal"

    # Re-import updated seed data -> must NOT overwrite Alice or Team Alpha rename
    app_ctx["seed_path"].write_text(
        json.dumps(
            [
                {
                    "team_code": "TEAM-001",
                    "team_name": "Team Alpha Overwrite Attempt",
                    "leader_name": "Alice Tester",
                    "school_or_org": "State U",
                    "members": [
                        {
                            "attendee_id": "T-001",
                            "full_name": "Alice Overwrite",
                            "food_preference": "Unset",
                            "notes": "OVERWRITE",
                        },
                        {
                            "attendee_id": "T-003",
                            "full_name": "Charlie New",
                            "role": "member",
                            "food_preference": "Vegan",
                        },
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    sync_stats = sync_seed_attendees(db_path=app_ctx["db_path"], seed_path=app_ctx["seed_path"])
    assert sync_stats == {"inserted": 1, "skipped": 1, "total": 3}

    after = client.get(f"/api/teams/{team['id']}").get_json()["team"]
    assert after["team_name"] == "Alpha Renamed"
    alice_after = next(m for m in after["members"] if m["attendee_id"] == "T-001")
    assert alice_after["checked_in"] is True
    assert alice_after["id_verified"] is True
    assert alice_after["food_preference"] == "Veg"
    assert alice_after["notes"] == "Verified via student portal"


def test_walkin_team_and_add_member_to_team(app_ctx):
    client = app_ctx["client"]
    _login(client)

    wt = client.post(
        "/api/teams/walkin",
        json={
            "team_name": "Spark Squad",
            "leader_name": "Dana Walkin",
            "members": ["Dana Walkin", "Eli Walkin"],
            "school_or_org": "Metro College",
            "food_preference": "Veg",
            "id_verified": True,
            "checked_in": True,
            "notes": "Desk signup",
        },
    )
    assert wt.status_code == 201
    wt_data = wt.get_json()
    team_id = wt_data["team"]["id"]
    assert wt_data["team"]["team_code"] == "WALKIN-T-001"
    assert len(wt_data["team"]["members"]) == 2
    assert wt_data["team"]["stats"]["veg"] if "veg" in wt_data["team"]["stats"] else wt_data["team"]["stats"]["food_counts"]["Veg"] == 2

    # Add a third member directly on that team's screen
    m3 = client.post(
        f"/api/teams/{team_id}/members",
        json={
            "full_name": "Fay Latecomer",
            "role": "mentor",
            "food_preference": "Non-Veg",
            "id_verified": False,
            "checked_in": True,
        },
    )
    assert m3.status_code == 201
    m3_data = m3.get_json()
    assert m3_data["attendee"]["role"] == "mentor"
    assert m3_data["attendee"]["food_preference"] == "Non-Veg"
    assert len(m3_data["team"]["members"]) == 3


def test_csv_export_and_online_backup(app_ctx):
    client = app_ctx["client"]
    _login(client)

    csv_resp = client.get("/export/csv")
    assert csv_resp.status_code == 200
    text = csv_resp.data.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][0] == "team_code"
    assert "food_preference" in rows[0]
    assert len(rows) == 3

    cli_backup = create_timestamped_backup(
        output_dir=app_ctx["tmp_path"] / "cli_backups",
        db_path=app_ctx["db_path"],
    )
    assert cli_backup.is_file()

    backup_resp = client.get("/export/backup")
    assert backup_resp.status_code == 200
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        tf.write(backup_resp.data)
        tmp_backup_path = Path(tf.name)
    try:
        conn = sqlite3.connect(str(tmp_backup_path))
        count = conn.execute("SELECT COUNT(*) FROM attendees").fetchone()[0]
        conn.close()
        assert count == 2
    finally:
        tmp_backup_path.unlink(missing_ok=True)


def test_real_spreadsheet_seed_sync_imports_all_17_teams(tmp_path: Path):
    real_db = tmp_path / "real_seed.db"
    stats = sync_seed_attendees(db_path=real_db)
    conn = get_connection(real_db)
    try:
        teams = conn.execute("SELECT team_name, id_doc_urls FROM teams ORDER BY id ASC").fetchall()
    finally:
        conn.close()

    team_names = {r["team_name"] for r in teams}
    assert len(teams) == 20
    assert "QuadCode" in team_names
    assert "Pepsicola" in team_names
    assert "Kernel Panic" in team_names
    assert "Nexora" in team_names
    assert "Akth" in team_names
    assert "Team Shristi" in team_names
    assert "System32" in team_names
    for excluded in ("Leather Jacket", "Index Zero"):
        assert excluded not in team_names

    quadcode = next(r for r in teams if r["team_name"] == "QuadCode")
    assert "1jXmrtjwbMMUUgZmLIopWxZifd-Jhq2HG" in quadcode["id_doc_urls"]
    assert stats["inserted"] == stats["total"]
    assert stats["total"] >= 45


def test_verify_payment_and_id_links_render_on_team_page(app_ctx):
    client = app_ctx["client"]
    _login(client)

    conn = get_connection(app_ctx["db_path"])
    try:
        conn.execute(
            "UPDATE teams SET id_doc_urls = ? WHERE id = 1",
            (json.dumps(["https://drive.google.com/open?id=id1", "https://drive.google.com/open?id=id2"]),),
        )
        conn.commit()
    finally:
        conn.close()

    html = client.get("/teams/1").data.decode("utf-8")
    assert "Verify Payment" in html
    assert "Registration Doc" not in html
    assert "View ID 1" in html
    assert "View ID 2" in html
    assert "View IDs" not in html
    assert "team-info-table" in html
    assert "btn-highlight" in html
    assert "https://drive.google.com/open?id=id1" in html

    anon_client = app_ctx["app"].test_client()
    login_html = anon_client.get("/login").data.decode("utf-8")
    assert 'rel="icon"' in login_html
    assert "logo.svg" in login_html
    assert "brandmark.svg" in login_html


def test_shared_mentor_shows_other_teams(tmp_path: Path):
    db_path = tmp_path / "shared.db"
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "STAFF_PASSWORD": "pin",
            "DATABASE_PATH": str(db_path),
        }
    )
    client = app.test_client()
    _login(client, "pin")

    teams = client.get("/api/teams").get_json()["teams"]
    trustmebro = next(t for t in teams if t["team_name"] == "TrustMeBro")
    akth = next(t for t in teams if t["team_name"] == "Akth")

    detail = client.get(f"/api/teams/{trustmebro['id']}").get_json()["team"]
    mentor = next(m for m in detail["members"] if m["role"] == "mentor")
    other_names = {o["team_name"] for o in mentor["other_mentor_teams"]}
    assert "Akth" in other_names

    html = client.get(f"/teams/{akth['id']}").data.decode("utf-8")
    assert "TrustMeBro" in html


