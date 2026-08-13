"""Widget-side contact-email read/update for the email-OTP unlock flow
(Sprint 8/9.x) -- public, unauthenticated, same trust boundary as
review_submission (app/services/student_submissions.py): the same browser
session continuing its own just-created submission, never a CRM/admin
action."""

from pydantic import BaseModel, EmailStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.student_submissions import _SELECT_CONTACT_FOR_REVIEW, SubmissionNotFoundError


class ChangeContactEmailRequest(BaseModel):
    email: EmailStr


# The resend-otp endpoint always sends to whatever is CURRENTLY on file,
# never a caller-supplied address (that would let /resend-otp be used to
# spam an arbitrary email) -- reuses the exact same contact row
# _SELECT_CONTACT_FOR_REVIEW already reads.
_UPDATE_CONTACT_EMAIL = text("""
    UPDATE student_submission_contacts SET email = :email
    WHERE submission_id = :submission_id
    RETURNING submission_id
    """)


async def get_contact_email(engine: AsyncEngine, submission_id: str) -> str:
    """The resend-otp endpoint's own source of truth for where to send --
    always the row currently on file, never a value the caller passes in
    directly (see _UPDATE_CONTACT_EMAIL's own comment)."""
    async with engine.connect() as conn:
        contact = (
            await conn.execute(_SELECT_CONTACT_FOR_REVIEW, {"submission_id": submission_id})
        ).first()
    if contact is None:
        raise SubmissionNotFoundError(submission_id)
    return contact.email


async def update_contact_email(engine: AsyncEngine, submission_id: str, email: str) -> None:
    """The widget's email-change flow: an instant DB update, nothing else --
    the route handler is what also invalidates any in-flight OTP code and
    dispatches a fresh one to the new address (app/services/otp.py has no
    knowledge of Postgres, this function has no knowledge of OTP)."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _UPDATE_CONTACT_EMAIL, {"submission_id": submission_id, "email": email}
            )
        ).first()
    if row is None:
        raise SubmissionNotFoundError(submission_id)
