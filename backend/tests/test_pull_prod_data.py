"""scripts/pull_prod_data.py: direction-safety guards (hostname blocklist,
source==destination) and dry-run reporting. The actual pg_dump/pg_restore
subprocess call (run_pull) needs real Postgres client binaries and a real
source database -- covered by manual testing (see commit message / PR
description), not here."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pull_prod_data import (  # noqa: E402
    DestinationBlockedError,
    check_destination_is_safe,
    main,
)


def test_allows_a_normal_dev_destination() -> None:
    check_destination_is_safe(
        "postgresql+asyncpg://ai_recom:ai_recom@localhost:5432/ai_recom",
        "postgresql+asyncpg://ai_recom:ai_recom@some-prod-host:5432/ai_recom",
    )


@pytest.mark.parametrize(
    "dest_host",
    [
        "my-production-server",
        "PROD-db.internal",
        "prod",
        "app-production.example.com",
    ],
)
def test_blocks_a_production_sounding_destination_hostname(dest_host: str) -> None:
    with pytest.raises(DestinationBlockedError, match="production blocklist"):
        check_destination_is_safe(
            f"postgresql+asyncpg://u:p@{dest_host}:5432/db",
            "postgresql+asyncpg://u:p@some-other-host:5432/db",
        )


def test_blocks_when_source_and_destination_are_identical() -> None:
    url = "postgresql+asyncpg://ai_recom:ai_recom@localhost:5432/ai_recom"
    with pytest.raises(DestinationBlockedError, match="identical"):
        check_destination_is_safe(url, url)


def test_blocklist_check_runs_before_any_source_connection_attempt() -> None:
    """A garbage/unreachable --prod-db-url must still be blocked immediately
    by hostname, never attempted as a connection first."""
    with pytest.raises(DestinationBlockedError):
        check_destination_is_safe(
            "postgresql+asyncpg://u:p@production-host:5432/db",
            "not a valid connection string at all",
        )


def test_main_blocks_before_confirm_check_even_with_confirm_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@my-production-box:5432/db")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        exit_code = asyncio.run(
            main(
                ["--prod-db-url", "postgresql+asyncpg://u:p@unreachable-host:5432/db", "--confirm"]
            )
        )
    finally:
        get_settings.cache_clear()

    assert exit_code == 1
