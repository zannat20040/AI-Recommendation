"""seed exactly one initial admin account from BOOTSTRAP_ADMIN_EMAIL/
BOOTSTRAP_ADMIN_PASSWORD env vars -- automatic first-login account, no
manual docker-exec step

Revision ID: a1c7e5f92d34
Revises: 87f986ff1b35
Create Date: 2026-08-03 15:00:00.000000

Runs as part of the existing "alembic upgrade head" boot step (already in
the Docker entrypoint) -- no new logic, no new runtime checks outside this
migration itself, no race condition: Alembic already guarantees this
migration's upgrade() body runs at most once per database (tracked in
alembic_version), so the emptiness check below is defense-in-depth, not
the thing actually preventing a duplicate run.

Deliberately env-var-driven, not a fixed/hardcoded password: baking a
known password (even hashed) directly into this file would mean the exact
same credential exists identically on every environment that ever runs
this migration -- every dev machine, every CI run, every deploy-simulation,
and the real production VPS -- forever, in git history. The operator sets
BOOTSTRAP_ADMIN_PASSWORD themselves in .env.prod before the very first
deploy (see .env.prod.example / DEPLOY.md), so each real deployment gets
its own credential that was never committed anywhere.

Only seeds if admin_users is genuinely empty -- if an account already
exists (e.g. this environment was bootstrapped the old manual way before
upgrading to this migration), this is a no-op, not a duplicate/overwrite.
If admin_users IS empty and the env vars are missing/blank, this fails the
migration loudly (RuntimeError) rather than silently skipping: a
production deploy that boots clean but has no way to ever log in is a far
worse, harder-to-notice failure than an obvious startup crash.

Use this account once to log in, then immediately create your real
personal account via the admin UI (/settings/users) and disable this one
(PATCH is_active=false via that same page) -- it's a bootstrap credential,
not meant for ongoing use.
"""

import os
from collections.abc import Sequence
from uuid import uuid4

from alembic import op
from sqlalchemy import text

from app.core.admin_auth import hash_password
from app.services.admin_users import MIN_PASSWORD_LENGTH

revision: str = "a1c7e5f92d34"
down_revision: str | None = "87f986ff1b35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    existing_count = conn.execute(text("SELECT COUNT(*) FROM admin_users")).scalar_one()
    if existing_count > 0:
        return

    email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip()
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")

    if not email or not password:
        raise RuntimeError(
            "admin_users is empty and BOOTSTRAP_ADMIN_EMAIL/BOOTSTRAP_ADMIN_PASSWORD "
            "are not both set -- this deploy would have no way to ever log into the "
            "admin panel. Set both in .env.prod (see .env.prod.example) before "
            "deploying, or run backend/scripts/create_admin_user.py manually afterward "
            "if you'd rather not use env-var bootstrapping at all."
        )
    if len(password) < MIN_PASSWORD_LENGTH:
        raise RuntimeError(
            f"BOOTSTRAP_ADMIN_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters."
        )

    user_id = f"usr-{uuid4().hex[:12]}"
    conn.execute(
        text(
            "INSERT INTO admin_users (user_id, email, password_hash, role_id, is_active) "
            "VALUES (:user_id, :email, :password_hash, 'admin', TRUE)"
        ),
        {"user_id": user_id, "email": email, "password_hash": hash_password(password)},
    )


def downgrade() -> None:
    # Only ever removes the row THIS migration could have created (matched
    # by env-var email, not a blanket wipe) -- 87f986ff1b35's own downgrade
    # already drops the whole table if that's what's actually wanted.
    email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip()
    if not email:
        return
    conn = op.get_bind()
    conn.execute(text("DELETE FROM admin_users WHERE email = :email"), {"email": email})
