"""
Reset a DocFlow user's password from the server shell.

For when someone is locked out (there is no self-service reset yet). Anyone who can
run this already has shell access to the server, so it asks for nothing else.

    docker compose exec api python -m app.scripts.reset_password <username or email>
    docker compose exec api python -m app.scripts.reset_password admin --generate

Without --generate it prompts for the new password (input hidden). With --generate it
sets a random one and prints it once.
"""

import argparse
import getpass
import secrets
import string
import sys

from sqlalchemy import or_, select

from app.api.dependencies.auth_utils import get_hashed_password
from app.db.models import session
from app.db.tables.auth.auth import User
from app.db.tables.documents.documents_metadata import (  # noqa: F401  User's relationship needs it registered
    DocumentMetadata,
)

# Matches the signup rules in app/schemas/auth/bands.py.
MIN_LEN, MAX_LEN = 5, 14


def _generate() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(MAX_LEN))


def _prompt() -> str:
    first = getpass.getpass("New password: ")
    if getpass.getpass("Repeat it: ") != first:
        sys.exit("Passwords don't match; nothing changed.")
    return first


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset a DocFlow user's password.")
    parser.add_argument("user", help="username or email")
    parser.add_argument(
        "--generate", action="store_true", help="set a random password and print it"
    )
    args = parser.parse_args()

    password = _generate() if args.generate else _prompt()
    if not MIN_LEN <= len(password) <= MAX_LEN:
        sys.exit(f"Password must be {MIN_LEN}-{MAX_LEN} characters; nothing changed.")

    with session() as db:
        user = db.execute(
            select(User).where(or_(User.username == args.user, User.email == args.user))
        ).scalar_one_or_none()
        if user is None:
            sys.exit(f"No user with username or email '{args.user}'.")
        username = user.username  # read before commit, which expires the instance
        user.password = get_hashed_password(password)
        db.commit()

    print(f"Password reset for '{username}'.")
    if args.generate:
        print(f"New password: {password}")


if __name__ == "__main__":
    main()
