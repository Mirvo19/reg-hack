from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from db import BASE_DIR, get_database_path, init_db, run_online_backup


def create_timestamped_backup(
    output_dir: str | Path | None = None,
    db_path: str | Path | None = None,
) -> Path:
    """Create a consistent SQLite backup file using the Online Backup API."""
    resolved_db = get_database_path(db_path)
    init_db(resolved_db)

    target_dir = Path(output_dir).expanduser() if output_dir else resolved_db.parent / "backups"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest_file = target_dir / f"checkin-backup-{stamp}.db"
    return run_online_backup(dest_file, db_path=resolved_db)


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    parser = argparse.ArgumentParser(
        description="Safely back up the live SQLite check-in database using sqlite3 Online Backup API."
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        help="Directory to write the timestamped backup file (defaults to <db_dir>/backups).",
    )
    args = parser.parse_args()
    backup_path = create_timestamped_backup(output_dir=args.output_dir)
    print(f"Database backup written to: {backup_path}")


if __name__ == "__main__":
    main()
