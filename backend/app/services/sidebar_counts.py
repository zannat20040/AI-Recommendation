"""The numbers shown next to the admin sidebar's menu items, in one query.

Each count matches the length of the list its own page endpoint returns, and is
only given to a role that holds that page's read permission."""

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class SidebarCounts(BaseModel):
    """None means the role may not see that page, so no badge is shown."""

    universities: int | None = None
    alumni: int | None = None
    records: int | None = None
    leads: int | None = None
    roles: int | None = None
    users: int | None = None
    course_entries: int | None = None


# field -> (permission needed, scalar count query); both are fixed, code-defined text.
_COUNTS: dict[str, tuple[str, str]] = {
    "universities": ("universities:read", "SELECT count(*) FROM university_metadata"),
    "alumni": ("alumni:read", "SELECT count(*) FROM alumni_profiles"),
    "records": (
        "records:read",
        "SELECT count(*) FROM student_submission_ai_responses ai "
        "JOIN student_submissions s ON s.submission_id = ai.submission_id "
        "JOIN student_submission_contacts c ON c.submission_id = ai.submission_id",
    ),
    "leads": (
        "leads:read",
        "SELECT count(*) FROM student_submissions s "
        "JOIN student_submission_contacts c ON c.submission_id = s.submission_id",
    ),
    "roles": ("admin:manage_users", "SELECT count(*) FROM admin_roles"),
    "users": ("admin:manage_users", "SELECT count(*) FROM admin_users"),
    "course_entries": (
        "course_entries:read",
        "SELECT count(*) FROM university_pdf_course_entries ce "
        "JOIN university_metadata um ON um.master_university_id = ce.master_university_id",
    ),
}

_SELECT_PERMISSION_KEYS = text(
    "SELECT permission_key FROM admin_role_permissions WHERE role_id = :role_id"
)


async def get_sidebar_counts(engine: AsyncEngine, role_id: str) -> SidebarCounts:
    async with engine.connect() as conn:
        rows = await conn.execute(_SELECT_PERMISSION_KEYS, {"role_id": role_id})
        allowed = {row.permission_key for row in rows}
        wanted = {name: query for name, (perm, query) in _COUNTS.items() if perm in allowed}
        if not wanted:
            return SidebarCounts()
        columns = ", ".join(f"({query}) AS {name}" for name, query in wanted.items())
        result = await conn.execute(text(f"SELECT {columns}"))
        return SidebarCounts(**result.mappings().one())
