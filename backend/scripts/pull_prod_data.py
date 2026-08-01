"""Manual, one-off production -> dev Postgres data pull (2026-08 decision:
full-DB dump, no PII redaction -- dev currently has the same access control
as production, since neither has an admin-panel login yet, only the
server-to-server CRM_SHARED_SECRET gate).

Direction safety is the entire point of this script's design, since
redaction is deliberately NOT a safeguard here:

- The DESTINATION is never a CLI argument. It is always this environment's
  own settings.database_url (app.core.config.get_settings()) -- i.e.
  wherever you're running this script FROM, as dev. There is no --dest
  flag to typo or accidentally swap with --prod-db-url.
- The SOURCE is a separate, explicit --prod-db-url argument. Deliberately
  never read from .env, so a real prod connection string never ends up
  sitting in a default file out of habit. Strongly recommended: point this
  at a READ-ONLY Postgres role/replica on the production side, so even a
  bug in this script is physically incapable of writing back to production
  (pg_dump itself only ever issues read queries against --prod-db-url
  regardless, but a read-only role is a real second layer, not just this
  script's own good behavior).
- Before touching anything, the DESTINATION hostname is checked against
  DESTINATION_HOSTNAME_BLOCKLIST below. This blocks an accidental
  prod-into-prod run (e.g. this script executed ON a production box by
  mistake) even with --confirm passed -- the human reading the printed
  plan is not the only safeguard.
- Dry run by default: without --confirm, this prints the resolved plan
  (source/destination host + db name, real row counts read from the
  source) and exits without running pg_dump/pg_restore.
- Manual invocation only. Never scheduled, never wired into Celery or CI.

Known limitations (deliberately out of scope for this first version):
- Pinecone vectors are NOT copied. Re-run this app's own embedding/
  delta-check pipeline against the newly-restored rows if dev matching
  needs to work against the pulled data.
- PDF blobs referenced by storage_path are NOT copied (prod's spaces://
  storage backend doesn't exist yet -- only local:// is implemented, see
  app/services/pdf_sources.py -- so this is moot for now).
- pg_dump's full output is held in memory before being piped to
  pg_restore. Fine at this project's current data volume; would need
  streaming (a subprocess pipe instead of capture_output) if the
  production database grows large enough for that to matter.

Usage:
    python scripts/pull_prod_data.py --prod-db-url <url>              # dry run
    python scripts/pull_prod_data.py --prod-db-url <url> --confirm    # actually pulls

Requires the pg_dump/pg_restore client binaries on PATH.
"""

import argparse
import asyncio
import subprocess
import sys
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings

# Checked against the DESTINATION only -- see module docstring. Add the real
# production hostname here once one exists, so this guard has teeth even
# after "production" stops being a placeholder word.
DESTINATION_HOSTNAME_BLOCKLIST = ("prod", "production")


class DestinationBlockedError(RuntimeError):
    pass


def _hostname(pg_url: str) -> str:
    return (urlparse(pg_url).hostname or "").lower()


def _db_name(pg_url: str) -> str:
    return urlparse(pg_url).path.lstrip("/")


def _to_pg_tool_url(sqlalchemy_url: str) -> str:
    """pg_dump/pg_restore expect a plain postgresql:// URL, not SQLAlchemy's
    +asyncpg dialect suffix."""
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://")


def check_destination_is_safe(dest_url: str, source_url: str) -> None:
    """Raises DestinationBlockedError if it's not safe to pull data INTO
    dest_url. Called before anything else, dry-run or not."""
    host = _hostname(dest_url)
    for blocked in DESTINATION_HOSTNAME_BLOCKLIST:
        if blocked in host:
            raise DestinationBlockedError(
                f"Refusing to pull data INTO a destination whose hostname "
                f"({host!r}) matches the production blocklist ({blocked!r}). "
                "This script's destination is always this environment's own "
                "DATABASE_URL -- if you're seeing this, either this really is "
                "a production box (never run this here) or DATABASE_URL is "
                "misconfigured."
            )
    if dest_url == source_url:
        raise DestinationBlockedError(
            "--prod-db-url is identical to this environment's own "
            "DATABASE_URL -- refusing to pull a database into itself."
        )


async def table_row_counts(pg_url: str) -> dict[str, int]:
    engine = create_async_engine(pg_url)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT relname, n_live_tup FROM pg_stat_user_tables ORDER BY relname")
            )
            return {row.relname: row.n_live_tup for row in result}
    finally:
        await engine.dispose()


def print_plan(source_url: str, dest_url: str, source_counts: dict[str, int]) -> None:
    print("=== Production -> dev data pull: PLAN ===")
    print(f"  SOURCE (read-only dump FROM): {_hostname(source_url)} / {_db_name(source_url)}")
    print(f"  DESTINATION (restore INTO):   {_hostname(dest_url)} / {_db_name(dest_url)}")
    print()
    print("  Approximate row counts at source (full DB, every table pulled):")
    if source_counts:
        for name, count in source_counts.items():
            print(f"    {name}: {count}")
    else:
        print("    (no user tables found)")
    print()
    print("  This is a DRY RUN -- nothing has been touched. Re-run with --confirm to execute.")


def run_pull(source_url: str, dest_url: str) -> None:
    source_pg_url = _to_pg_tool_url(source_url)
    dest_pg_url = _to_pg_tool_url(dest_url)
    print(f"Dumping {_hostname(source_pg_url)}/{_db_name(source_pg_url)} ...")
    dump = subprocess.run(
        ["pg_dump", "--no-owner", "--no-acl", "--format=custom", source_pg_url],
        capture_output=True,
        check=True,
    )
    print(f"Restoring into {_hostname(dest_pg_url)}/{_db_name(dest_pg_url)} ...")
    subprocess.run(
        ["pg_restore", "--no-owner", "--no-acl", "--clean", "--if-exists", "--dbname", dest_pg_url],
        input=dump.stdout,
        check=True,
    )
    print("Done. Postgres rows restored.")
    print(
        "Pinecone vectors and PDF blobs are NOT copied by this script -- see "
        "the module docstring's Known limitations."
    )


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--prod-db-url",
        required=True,
        help="Production Postgres connection string to pull FROM. Never read from "
        ".env. Strongly recommended: a READ-ONLY role/replica connection string.",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Actually run the pull. Without this flag, only prints the plan and exits.",
    )
    args = parser.parse_args(argv)

    dest_url = get_settings().database_url

    try:
        check_destination_is_safe(dest_url, args.prod_db_url)
    except DestinationBlockedError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1

    try:
        source_counts = await table_row_counts(args.prod_db_url)
    except Exception as exc:  # real connection/auth/network failures, reported plainly
        print(f"Could not connect to --prod-db-url: {exc}", file=sys.stderr)
        return 1

    print_plan(args.prod_db_url, dest_url, source_counts)

    if not args.confirm:
        return 0

    print()
    print("--confirm passed -- pulling now.")
    run_pull(args.prod_db_url, dest_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
