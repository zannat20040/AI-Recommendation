"""add admin_roles, admin_role_permissions, admin_users -- real per-user RBAC
for the admin panel

Revision ID: 87f986ff1b35
Revises: b6f3e08c9a17
Create Date: 2026-08-03 12:00:00.000000

Replaces require_shared_secret (app/core/auth.py) as the gate on the admin
panel's own routes (universities.py, alumni.py, pdfs.py,
admin_submissions_router) -- CRM's own routes (crm_router, submissions_router)
are untouched, still gated by the shared secret alone; this is a genuinely
separate system, not a replacement for that one.

Permission granularity is resource:action, not per-route and not a single
wildcard -- see the real reasoning in the PR/commit this shipped with.
Seeded here: one real role ('admin', full access) with all 7 real
permission keys that exist in code today, matching the real GET/POST/PATCH/
DELETE split across universities.py, pdfs.py, alumni.py, and
admin_submissions_router. A future second role (e.g. 'counsellor') is just
a new admin_roles row + a subset of these same keys in
admin_role_permissions -- no schema change needed.

No admin_users row is seeded here on purpose -- creating the first real
account is a deliberate manual step (backend/scripts/create_admin_user.py,
see DEPLOY.md), never baked into a migration with a default/known password.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "87f986ff1b35"
down_revision: str | None = "b6f3e08c9a17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERMISSION_KEYS = [
    "universities:read",
    "universities:write",
    "alumni:read",
    "alumni:write",
    "records:read",
    "leads:read",
    "leads:review",
    "admin:manage_users",  # create/list staff accounts, create roles, edit
    # role<->permission assignments -- itself just another key, not a
    # hardcoded "role == admin" check, so a future role could also get it
]


def upgrade() -> None:
    op.execute("""
        CREATE TABLE admin_roles (
            role_id       VARCHAR(50) PRIMARY KEY,
            display_name  VARCHAR(100) NOT NULL,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""
        CREATE TABLE admin_role_permissions (
            role_id         VARCHAR(50) NOT NULL REFERENCES admin_roles(role_id) ON DELETE CASCADE,
            permission_key  VARCHAR(100) NOT NULL,
            PRIMARY KEY (role_id, permission_key)
        )
    """)
    op.execute("""
        CREATE TABLE admin_users (
            user_id         VARCHAR(50) PRIMARY KEY,
            email           VARCHAR(255) UNIQUE NOT NULL,
            password_hash   VARCHAR(255) NOT NULL,
            role_id         VARCHAR(50) NOT NULL REFERENCES admin_roles(role_id),
            is_active       BOOLEAN DEFAULT TRUE,
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login_at   TIMESTAMP
        )
    """)

    op.execute("INSERT INTO admin_roles (role_id, display_name) VALUES ('admin', 'Administrator')")
    for key in _PERMISSION_KEYS:
        op.execute(
            "INSERT INTO admin_role_permissions (role_id, permission_key) "
            f"VALUES ('admin', '{key}')"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS admin_users")
    op.execute("DROP TABLE IF EXISTS admin_role_permissions")
    op.execute("DROP TABLE IF EXISTS admin_roles")
