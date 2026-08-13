"""One-time, manual bootstrap of the very first admin-panel account (see
DEPLOY.md's "First deploy only" section). Never automatic, never wired into
the boot sequence -- creating a privileged account should never happen
silently on a container restart, the same reasoning pull_prod_data.py and
migrate_pinecone_to_dev_account.py already apply to their own one-off,
sensitive production actions.

Must run INSIDE the backend container (docker exec), never from a local
dev machine -- postgres has no port exposed to the host at all in
docker-compose.prod.yml, so this is the only place that can reach the real
production DATABASE_URL.

Usage (module form is required -- `python scripts/create_admin_user.py` puts
only scripts/ on sys.path, not /app, so `import app...` fails inside the
container; `-m` puts the CWD, /app, on sys.path instead):
    python -m scripts.create_admin_user --email admin@shabujglobal.com

Password is ALWAYS entered interactively (getpass, hidden input, confirmed
twice) -- never a CLI argument, which would land in shell history.
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import admin_users


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--email", required=True, help="Email for the first admin account.")
    args = parser.parse_args(argv)

    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Passwords do not match.", file=sys.stderr)
        return 1

    engine = create_async_engine(get_settings().database_url)
    try:
        user = await admin_users.create_user(engine, args.email, password, role_id="admin")
    except admin_users.WeakPasswordError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    except admin_users.EmailAlreadyExistsError as exc:
        print(f"BLOCKED: an account with email {exc!r} already exists.", file=sys.stderr)
        return 1
    except admin_users.RoleNotFoundError as exc:
        print(
            f"BLOCKED: role {exc!r} does not exist -- has the admin RBAC migration run yet?",
            file=sys.stderr,
        )
        return 1
    finally:
        await engine.dispose()

    print(f"Created admin account: {user.email} (role: {user.role_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
