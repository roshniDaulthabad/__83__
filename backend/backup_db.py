"""Safe online SQLite backup & verification utility for AAROH operations database."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_DB = BACKEND_DIR / "data" / "aaroh_ops.db"
DEFAULT_BACKUP_DIR = BACKEND_DIR / "backups"
TIMEZONE = ZoneInfo("Asia/Kolkata")


def backup_sqlite_database(
    source_db: Path | str = DEFAULT_DB,
    backup_dir: Path | str = DEFAULT_BACKUP_DIR,
) -> Path:
    """Create an online consistent SQLite backup using sqlite3.Connection.backup() and verify integrity."""
    src_path = Path(source_db)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source database not found: {src_path}")

    out_dir = Path(backup_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TIMEZONE).strftime("%Y%m%d_%H%M%S")
    dest_path = out_dir / f"{src_path.stem}_{stamp}.db"

    with closing(sqlite3.connect(src_path, timeout=15.0)) as src_conn:
        with closing(sqlite3.connect(dest_path, timeout=15.0)) as dst_conn:
            src_conn.backup(dst_conn)
            check = dst_conn.execute("PRAGMA integrity_check;").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise RuntimeError(f"Backup integrity check failed: {check}")

    return dest_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Back up AAROH SQLite database safely online.")
    parser.add_argument("--source", default=str(DEFAULT_DB))
    parser.add_argument("--dest-dir", default=str(DEFAULT_BACKUP_DIR))
    args = parser.parse_args()
    out = backup_sqlite_database(args.source, args.dest_dir)
    print(f"Verified SQLite backup created at: {out}")
