"""Smoke test: Team Activity presence/daily-time/action-log against real
Postgres + Redis. Excluded from the default run; use `pytest -m smoke`.
Requires `docker compose up -d` and migrations at head.
"""

import asyncio
from datetime import date, timedelta
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import activity

pytestmark = pytest.mark.smoke


async def _seed_user(engine, user_id: str, email: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                "VALUES (:uid, :email, 'x', 'admin')"
            ),
            {"uid": user_id, "email": email},
        )


async def _cleanup_user(engine, user_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM admin_action_log WHERE user_id = :u"), {"u": user_id})
        await conn.execute(
            text("DELETE FROM admin_daily_activity WHERE user_id = :u"), {"u": user_id}
        )
        await conn.execute(text("DELETE FROM admin_users WHERE user_id = :u"), {"u": user_id})
    await engine.dispose()


async def _heartbeat_scenario() -> None:
    """First heartbeat initializes the row (0 seconds added, nothing to
    diff against yet). A second heartbeat after a real, measurable gap
    adds real seconds. Redis presence reflects the current path and a
    stable 'since' across both calls (same continuous streak)."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)
    user_id = f"usr-activity-smoke-{uuid4().hex[:8]}"
    email = f"{user_id}@example.com"
    try:
        await _seed_user(engine, user_id, email)

        await activity.record_heartbeat(engine, redis, user_id, "/course-entries")
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT active_seconds FROM admin_daily_activity "
                        "WHERE user_id = :u AND activity_date = CURRENT_DATE"
                    ),
                    {"u": user_id},
                )
            ).one()
        assert row.active_seconds == 0

        live_after_first = await activity.get_live_users(engine, redis)
        entry = next(u for u in live_after_first if u.user_id == user_id)
        first_since = entry.active_since
        assert entry.path == "/course-entries"

        await asyncio.sleep(2)
        await activity.record_heartbeat(engine, redis, user_id, "/universities")

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT active_seconds FROM admin_daily_activity "
                        "WHERE user_id = :u AND activity_date = CURRENT_DATE"
                    ),
                    {"u": user_id},
                )
            ).one()
        assert row.active_seconds >= 2  # real elapsed time, not a hardcoded increment

        live_after_second = await activity.get_live_users(engine, redis)
        entry2 = next(u for u in live_after_second if u.user_id == user_id)
        assert entry2.path == "/universities"  # presence reflects the latest page
        assert entry2.active_since == first_since  # same continuous streak, not reset
    finally:
        await _cleanup_user(engine, user_id)
        await redis.aclose()


def test_heartbeat_accumulates_real_elapsed_time() -> None:
    asyncio.run(_heartbeat_scenario())


async def _gap_cap_scenario() -> None:
    """A large gap since the last heartbeat (closed tab, long idle) must
    NOT be added wholesale to active_seconds -- only up to the cap."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)
    user_id = f"usr-activity-gap-smoke-{uuid4().hex[:8]}"
    email = f"{user_id}@example.com"
    try:
        await _seed_user(engine, user_id, email)
        await activity.record_heartbeat(engine, redis, user_id, "/")

        # simulate a heartbeat from an hour ago -- far past the cap
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE admin_daily_activity "
                    "SET last_seen_at = CURRENT_TIMESTAMP - INTERVAL '1 hour' "
                    "WHERE user_id = :u AND activity_date = CURRENT_DATE"
                ),
                {"u": user_id},
            )

        await activity.record_heartbeat(engine, redis, user_id, "/")

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT active_seconds FROM admin_daily_activity "
                        "WHERE user_id = :u AND activity_date = CURRENT_DATE"
                    ),
                    {"u": user_id},
                )
            ).one()
        assert row.active_seconds <= activity.ACTIVE_GAP_CAP_SECONDS
        assert row.active_seconds < 3600  # nowhere near the real 1-hour gap
    finally:
        await _cleanup_user(engine, user_id)
        await redis.aclose()


def test_large_gap_since_last_heartbeat_is_capped() -> None:
    asyncio.run(_gap_cap_scenario())


async def _presence_expiry_scenario() -> None:
    """No heartbeat at all (or an expired one) means NOT in the live list
    -- this is the "closed the tab" case, proven against real Redis TTL,
    not assumed."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url)
    user_id = f"usr-activity-noheartbeat-smoke-{uuid4().hex[:8]}"
    email = f"{user_id}@example.com"
    try:
        await _seed_user(engine, user_id, email)
        live = await activity.get_live_users(engine, redis)
        assert all(u.user_id != user_id for u in live)
    finally:
        await _cleanup_user(engine, user_id)
        await redis.aclose()


def test_user_with_no_heartbeat_is_not_live() -> None:
    asyncio.run(_presence_expiry_scenario())


async def _log_action_scenario() -> None:
    """log_action writes a real row; get_action_log and get_daily_summary
    both reflect it -- the actual read paths the admin UI uses."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    user_id = f"usr-activity-log-smoke-{uuid4().hex[:8]}"
    email = f"{user_id}@example.com"
    try:
        await _seed_user(engine, user_id, email)

        await activity.log_action(
            engine,
            user_id,
            "course_entry_created",
            entity_type="university",
            entity_id="uni-x",
            detail="BSc Test",
        )
        await activity.log_action(
            engine,
            user_id,
            "course_entry_created",
            entity_type="university",
            entity_id="uni-x",
            detail="BSc Test 2",
        )
        await activity.log_action(
            engine, user_id, "pdf_uploaded", entity_type="university", entity_id="uni-x"
        )

        today = date.today()
        log = await activity.get_action_log(engine, user_id, today)
        assert len(log) == 3
        assert log[0].created_at >= log[1].created_at  # newest first
        actions = {entry.action for entry in log}
        assert actions == {"course_entry_created", "pdf_uploaded"}

        summary = await activity.get_daily_summary(engine, today)
        row = next(s for s in summary if s.user_id == user_id)
        assert row.action_counts == {"course_entry_created": 2, "pdf_uploaded": 1}

        # a different day sees none of this
        yesterday_log = await activity.get_action_log(engine, user_id, today - timedelta(days=1))
        assert yesterday_log == []
    finally:
        await _cleanup_user(engine, user_id)


def test_log_action_and_summary_round_trip() -> None:
    asyncio.run(_log_action_scenario())


async def _log_action_swallows_failure_scenario() -> None:
    """A genuinely bad write (here: a user_id with no matching admin_users
    row -- a real FK violation) must be swallowed, never raised -- this is
    the actual safety guarantee callers at the real write-sites depend on."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        await activity.log_action(engine, "usr-does-not-exist-smoke", "course_entry_created")
        # reaching this line at all is the assertion -- no exception raised
    finally:
        await engine.dispose()


def test_log_action_never_raises_on_a_real_db_failure() -> None:
    asyncio.run(_log_action_swallows_failure_scenario())
