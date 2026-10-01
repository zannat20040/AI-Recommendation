"""Widget-side contact-email read/update -- public, unauthenticated, same
trust boundary as review_submission (app/services/student_submissions.py):
the same browser session continuing its own just-created submission, never
a CRM/admin action.

Originally built for the Sprint 8/9.x email-OTP unlock flow (removed
2026-10); now used by the email-gated full-report flow instead
(app/api/routes/widget.py's request_report route calls
update_contact_email directly, and report_delivery.py's send_match_report
Celery task calls get_contact_email to know where to send the report
link)."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.student_submissions import _SELECT_CONTACT_FOR_REVIEW, SubmissionNotFoundError

_UPDATE_CONTACT_EMAIL = text("""
    UPDATE student_submission_contacts SET email = :email
    WHERE submission_id = :submission_id
    RETURNING submission_id
    """)


async def get_contact_email(engine: AsyncEngine, submission_id: str) -> str:
    """Always the row currently on file -- send_match_report's own source
    of truth for where to email the report link."""
    async with engine.connect() as conn:
        contact = (
            await conn.execute(_SELECT_CONTACT_FOR_REVIEW, {"submission_id": submission_id})
        ).first()
    if contact is None:
        raise SubmissionNotFoundError(submission_id)
    return contact.email


async def update_contact_email(engine: AsyncEngine, submission_id: str, email: str) -> None:
    """The widget's email-change flow: an instant DB update, nothing else.
    Called directly by request_report (app/api/routes/widget.py) to save
    the address a student wants their report sent to."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_CONTACT_EMAIL, {"submission_id": submission_id, "email": email}
            )
        ).first()
    if row is None:
        raise SubmissionNotFoundError(submission_id)
