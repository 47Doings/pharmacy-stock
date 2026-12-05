"""Add a user, reset a password, or switch a user off. Run on the server.

    python create_user.py ama admin
    python create_user.py kofi staff
    python create_user.py kofi off
"""

import sys
from getpass import getpass
from pathlib import Path

from auth import MIN_PASSWORD, hash_password
from main import connect


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("admin", "staff", "off"):
        sys.exit(__doc__)
    name, role = sys.argv[1].strip().lower(), sys.argv[2]

    with connect() as db:
        db.execute((Path(__file__).parent / "schema.sql").read_text())
        if role == "off":
            row = db.execute(
                "UPDATE users SET active = FALSE WHERE username = %s RETURNING 1", (name,)
            ).fetchone()
            if not row:
                sys.exit("no such user")
        else:
            password = getpass(f"New password for {name} (hidden as you type): ")
            if len(password) < MIN_PASSWORD:
                sys.exit(f"use at least {MIN_PASSWORD} characters")
            if password != getpass("Type it again: "):
                sys.exit("they don't match")
            db.execute(
                """
                INSERT INTO users (username, password_hash, role)
                VALUES (%s, %s, %s)
                ON CONFLICT (username) DO UPDATE SET
                    password_hash = EXCLUDED.password_hash, role = EXCLUDED.role,
                    active = TRUE, failed = 0, locked_until = NULL
                """,
                (name, hash_password(password), role),
            )
        # any change signs that person out everywhere
        db.execute("DELETE FROM sessions WHERE username = %s", (name,))
    print("done")


if __name__ == "__main__":
    main()