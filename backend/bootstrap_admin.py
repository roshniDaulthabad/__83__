"""One-time secure CLI bootstrap script for creating the first AAROH ADMIN account.

Reads credentials from environment variables (AAROH_ADMIN_FULL_NAME,
AAROH_ADMIN_USERNAME, AAROH_ADMIN_EMAIL, AAROH_ADMIN_PASSWORD) or prompts
interactively when not provided. Never hardcodes default credentials.
Refuses to run if an active ADMIN account already exists.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from operations_repository import (  # noqa: E402
    ConflictError,
    SQLiteOperationsRepository,
    ValidationError,
)


def main() -> int:
    repo = SQLiteOperationsRepository()

    full_name = os.getenv("AAROH_ADMIN_FULL_NAME", "").strip()
    username = os.getenv("AAROH_ADMIN_USERNAME", "").strip()
    email = os.getenv("AAROH_ADMIN_EMAIL", "").strip()
    password = os.getenv("AAROH_ADMIN_PASSWORD", "")

    if not full_name:
        full_name = input("Admin full name: ").strip()
    if not username:
        username = input("Admin username (lowercase, min 3 chars): ").strip()
    if not email:
        email = input("Admin email: ").strip()
    if not password:
        password = getpass.getpass("Admin password (min 8 chars): ")
        confirm = getpass.getpass("Confirm admin password: ")
        if password != confirm:
            print("ERROR: Passwords do not match.", file=sys.stderr)
            return 1

    try:
        admin = repo.bootstrap_admin(
            full_name=full_name,
            username=username,
            email=email,
            password=password,
        )
    except (ConflictError, ValidationError) as exc:
        print(f"BOOTSTRAP REFUSED: {exc}", file=sys.stderr)
        return 1

    print(f"First ADMIN created: {admin['user_id']} ({admin['username']}, {admin['email']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
