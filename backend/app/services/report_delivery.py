"""Orchestrates the 4 real steps behind the email-gated full report
(app.worker.send_match_report Celery task calls send_match_report
below): read the already-persisted full-depth MatchResult, render it as
a PDF (app.services.report_pdf), create a time-limited access token
(app.services.report_access), and email the student a download link
(app.services.email) -- never an attachment, see email_render.py's own
report-ready template for why.

Never raises -- same soft-fail posture as persist_ai_response (logs and
returns on any missing-data/Redis/send failure), since this runs inside a
Celery task with no request/response to report an error back to; a
failed report generation shouldn't crash the worker or retry forever over
something like a since-deleted submission."""

import logging

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.email import send_report_ready_email
from app.services.report_access import create_report_token
from app.services.report_pdf import render_match_report_pdf
from app.services.student_submission_admin import get_latest_ai_response
from app.services.student_submission_contact import get_contact_email
from app.services.student_submissions import SubmissionNotFoundError

logger = logging.getLogger(__name__)


async def send_match_report(
    engine: AsyncEngine, redis: Redis, settings: Settings, submission_id: str
) -> None:
    try:
        result = await get_latest_ai_response(engine, submission_id)
        if result is None:
            logger.warning(
                "no stored AI response for submission %r -- nothing to report on", submission_id
            )
            return

        try:
            email = await get_contact_email(engine, submission_id)
        except SubmissionNotFoundError:
            logger.warning("submission %r not found -- cannot send a report", submission_id)
            return

        # rendered once here just to fail fast/loud on genuinely bad stored
        # data (e.g. a malformed response_json) before ever creating a
        # token or sending an email -- GET /widget/reports/{token}
        # re-renders fresh from the same stored result when the student
        # actually opens the link, per that route's own "always fresh,
        # never cached" convention.
        render_match_report_pdf(result)

        token = await create_report_token(redis, submission_id)
        if token is None:
            logger.warning(
                "could not create a report token for submission %r (Redis unavailable?)",
                submission_id,
            )
            return

        report_url = f"{settings.backend_base_url.rstrip('/')}/widget/reports/{token}"
        await send_report_ready_email(settings, email, report_url)
    except Exception:
        # Never let a report-generation failure crash/retry-loop the
        # Celery worker over something like a malformed stored response_json
        # or an xhtml2pdf rendering edge case -- same "degrade, don't
        # crash" posture persist_ai_response's own broad except applies.
        logger.warning(
            "match-report generation failed for submission %r", submission_id, exc_info=True
        )
