"""Bootstrap fresh SQLite state and prompt for a new local owner password."""
import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from audience_intelligence.app.auth import hash_password
from audience_intelligence.app.database import Database
from audience_intelligence.app.repository import Repository

FOUNDER_EMAIL = "owner@example.invalid"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--display-name", default="Owner")
    parser.add_argument("--workspace", default="Message Found")
    parser.add_argument("--reset", action="store_true", help="set a new password for the existing account")
    parser.add_argument("--password-stdin", action="store_true", help="read the password from stdin instead of prompting")
    args = parser.parse_args()

    args.database.parent.mkdir(parents=True, exist_ok=True)
    database = Database(args.database.resolve())
    applied = database.migrate()
    repository = Repository(database)
    existing = repository.user_by_email(FOUNDER_EMAIL)
    if existing and not args.reset:
        print(f"account already exists ({FOUNDER_EMAIL}); use --reset to set a new password")
        return 1

    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("New founder password (hidden): ")
        if password != getpass.getpass("Repeat it: "):
            print("passwords did not match; nothing was changed", file=sys.stderr)
            return 2
    if len(password) < 12:
        print("use at least 12 characters; nothing was changed", file=sys.stderr)
        return 2

    if existing:
        with database.transaction() as connection:
            connection.execute("UPDATE users SET password_hash=? WHERE email=?", (hash_password(password), FOUNDER_EMAIL))
            connection.execute("DELETE FROM sessions WHERE user_id=?", (existing["id"],))
        print("password changed; existing sessions were signed out")
    else:
        repository.create_admin(
            FOUNDER_EMAIL, args.display_name, hash_password(password), workspace_name=args.workspace,
            per_user_limit=1, global_limit=2, cost_ceiling_usd=100.0,
        )
        print(f"founder account created ({FOUNDER_EMAIL})")
    if applied:
        print(f"migrations applied: {len(applied)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
