"""Real role + user + session helpers for tests that prove permission checks hit the DB."""

import asyncio
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.admin_auth import create_session, hash_password
from app.core.config import get_settings


def _create_restricted_role_session(role_id: str, grants: list[str]) -> tuple[str, str]:
    """Real role + real user + real session (create_session, same as
    test_files.py's own test_upload_rejects_a_role_without_files_write) --
    proves require_permission's actual DB lookup, not just a mocked
    dependency override."""
    email = f"{role_id}-{uuid4().hex[:8]}@example.com"

    async def setup() -> str:
        engine = create_async_engine(get_settings().database_url)
        redis = Redis.from_url(get_settings().redis_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO admin_roles (role_id, display_name) VALUES (:r, :r)"),
                    {"r": role_id},
                )
                for grant in grants:
                    await conn.execute(
                        text(
                            "INSERT INTO admin_role_permissions (role_id, permission_key) "
                            "VALUES (:r, :g)"
                        ),
                        {"r": role_id, "g": grant},
                    )
                user_id = f"usr-{uuid4().hex[:12]}"
                await conn.execute(
                    text(
                        "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                        "VALUES (:uid, :email, :hash, :role)"
                    ),
                    {
                        "uid": user_id,
                        "email": email,
                        "hash": hash_password("a-real-password-123"),
                        "role": role_id,
                    },
                )
            return await create_session(redis, user_id)
        finally:
            await engine.dispose()
            await redis.aclose()

    return asyncio.run(setup()), email


def _cleanup_restricted_role(role_id: str, email: str) -> None:
    async def cleanup() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM admin_users WHERE email = :e"), {"e": email})
                await conn.execute(
                    text("DELETE FROM admin_role_permissions WHERE role_id = :r"), {"r": role_id}
                )
                await conn.execute(
                    text("DELETE FROM admin_roles WHERE role_id = :r"), {"r": role_id}
                )
        finally:
            await engine.dispose()

    asyncio.run(cleanup())
