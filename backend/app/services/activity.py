"""Team Activity feature -- real-time presence + daily active-time +
action history for admin staff. See migration 4f718707f014's own
docstring for the full storage-shape reasoning; short version:

- "Who's online right now, on what page" is Redis-only, short-TTL,
  auto-expiring -- ephemeral by design, never written to Postgres.
- "How long was X active today" is ONE UPSERTed Postgres row per
  (user, day), accumulated per heartbeat -- never one row per heartbeat,
  so this table's growth is bounded by users x days, not request volume.
- "What did X actually do" only logs real writes (course entry
  added/edited/deleted, PDF uploaded, etc) via log_action() -- never page
  views/reads -- so it stays small and high-signal, and survives deletion
  of the thing it describes (the log row is independent of the entity).

log_action() is deliberately fire-and-forget: it swallows and logs its
own exceptions rather than raising, so a logging hiccup can never break
the real action a caller is describing. Callers just call it after their
real write has already succeeded -- no try/except needed at the call
site.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 90  # ~3x the frontend's 30s heartbeat interval --
# generous buffer so one missed heartbeat doesn't flicker someone offline.
ACTIVE_GAP_CAP_SECONDS = 90  # a gap since the last heartbeat longer than
# this (closed tab, sleeping laptop, missed heartbeats) never counts
# toward active time -- only genuinely continuous presence accumulates.


def _presence_key(user_id: str) -> str:
    return f"admin_presence:{user_id}"


class LiveUser(BaseModel):
    user_id: str
    email: str
    role_id: str
    path: str
    active_since: datetime


class DailySummary(BaseModel):
    user_id: str
    email: str
    role_id: str
    active_seconds: int
    action_counts: dict[str, int]


class ActionLogEntry(BaseModel):
    id: int
    action: str
    entity_type: str | None
    entity_id: str | None
    detail: str | None
    created_at: datetime


_UPSERT_DAILY_ACTIVITY = text("""
    INSERT INTO admin_daily_activity (user_id, activity_date, active_seconds, last_seen_at)
    VALUES (:user_id, CURRENT_DATE, 0, CURRENT_TIMESTAMP)
    ON CONFLICT (user_id, activity_date) DO UPDATE SET
        active_seconds = admin_daily_activity.active_seconds + LEAST(GREATEST(
            EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - admin_daily_activity.last_seen_at))::int, 0
        ), :cap),
        last_seen_at = CURRENT_TIMESTAMP
    """)


async def record_heartbeat(engine: AsyncEngine, redis: Redis, user_id: str, path: str) -> None:
    """One ping = refresh Redis presence (for the live view) + accumulate
    today's active_seconds (Postgres). The route calling this treats it
    as best-effort (see activity.py's heartbeat route) -- a hiccup here
    should never surface as an error to the user just browsing the app."""
    existing = await redis.get(_presence_key(user_id))
    since = datetime.now(UTC).isoformat()
    if existing:
        try:
            since = json.loads(existing)["since"]
        except (json.JSONDecodeError, KeyError, TypeError):
            pass  # malformed/expired-mid-read value -- start a fresh streak
    await redis.set(
        _presence_key(user_id),
        json.dumps({"path": path, "since": since}),
        ex=PRESENCE_TTL_SECONDS,
    )
    async with engine.begin() as conn:
        await conn.execute(
            _UPSERT_DAILY_ACTIVITY, {"user_id": user_id, "cap": ACTIVE_GAP_CAP_SECONDS}
        )


_SELECT_ACTIVE_ADMIN_USERS = text("""
    SELECT user_id, email, role_id FROM admin_users WHERE is_active = TRUE
    """)


async def get_live_users(engine: AsyncEngine, redis: Redis) -> list[LiveUser]:
    async with engine.connect() as conn:
        users = (await conn.execute(_SELECT_ACTIVE_ADMIN_USERS)).all()
    if not users:
        return []
    values = await redis.mget([_presence_key(u.user_id) for u in users])
    live: list[LiveUser] = []
    for user, raw in zip(users, values, strict=False):
        if raw is None:
            continue
        try:
            data = json.loads(raw)
            live.append(
                LiveUser(
                    user_id=user.user_id,
                    email=user.email,
                    role_id=user.role_id,
                    path=data["path"],
                    active_since=datetime.fromisoformat(data["since"]),
                )
            )
        except (json.JSONDecodeError, KeyError, ValueError):
            continue  # malformed/stale value -- just omit this user, not a hard error
    return live


_SELECT_DAILY_SUMMARY = text("""
    SELECT u.user_id, u.email, u.role_id, COALESCE(d.active_seconds, 0) AS active_seconds
    FROM admin_users u
    LEFT JOIN admin_daily_activity d
        ON d.user_id = u.user_id AND d.activity_date = :activity_date
    WHERE u.is_active = TRUE
    ORDER BY u.email
    """)

_SELECT_ACTION_COUNTS_FOR_DATE = text("""
    SELECT user_id, action, COUNT(*) AS n
    FROM admin_action_log
    WHERE created_at::date = :activity_date
    GROUP BY user_id, action
    """)


async def get_daily_summary(engine: AsyncEngine, activity_date: date) -> list[DailySummary]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_DAILY_SUMMARY, {"activity_date": activity_date})).all()
        count_rows = (
            await conn.execute(_SELECT_ACTION_COUNTS_FOR_DATE, {"activity_date": activity_date})
        ).all()
    counts_by_user: dict[str, dict[str, int]] = {}
    for row in count_rows:
        counts_by_user.setdefault(row.user_id, {})[row.action] = row.n
    return [
        DailySummary(
            user_id=row.user_id,
            email=row.email,
            role_id=row.role_id,
            active_seconds=row.active_seconds,
            action_counts=counts_by_user.get(row.user_id, {}),
        )
        for row in rows
    ]


_SELECT_ACTION_LOG_FOR_USER_DATE = text("""
    SELECT id, action, entity_type, entity_id, detail, created_at
    FROM admin_action_log
    WHERE user_id = :user_id AND created_at::date = :activity_date
    ORDER BY created_at DESC
    """)


async def get_action_log(
    engine: AsyncEngine, user_id: str, activity_date: date
) -> list[ActionLogEntry]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_ACTION_LOG_FOR_USER_DATE,
                {"user_id": user_id, "activity_date": activity_date},
            )
        ).all()
    return [
        ActionLogEntry(
            id=row.id,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            detail=row.detail,
            created_at=row.created_at,
        )
        for row in rows
    ]


_INSERT_ACTION_LOG = text("""
    INSERT INTO admin_action_log (user_id, action, entity_type, entity_id, detail)
    VALUES (:user_id, :action, :entity_type, :entity_id, :detail)
    """)


async def log_action(
    engine: AsyncEngine,
    user_id: str,
    action: str,
    *,
    entity_type: str | None = None,
    entity_id: str | None = None,
    detail: str | None = None,
) -> None:
    """Fire-and-forget: swallows its own exceptions (logged, not raised)
    so a logging failure can never break the real write action it's
    describing. Call this AFTER the real action has already succeeded."""
    try:
        async with engine.begin() as conn:
            await conn.execute(
                _INSERT_ACTION_LOG,
                {
                    "user_id": user_id,
                    "action": action,
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "detail": detail[:500] if detail else None,
                },
            )
    except Exception:
        logger.exception("failed to record action log entry (action=%s, user=%s)", action, user_id)
