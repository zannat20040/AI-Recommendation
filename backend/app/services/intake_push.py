"""Orchestration between the intake catalog and the scrape/chunk pipeline.

courses.py is pure catalog CRUD (no Pinecone/Redis/Celery). Everything that
has to touch the pipeline lives here, in the same layering as the legacy
course_entry_scrape_push.py:

push_intake      render this intake's PDF -> its OWN university_pdf_sources row
                 -> selective scrape of just that source, no metadata delta.
change_status    deactivating an intake flags its PDF source (soft, never a
                 delete); reactivating never resurrects chunks -- a fresh
                 push + manual cutover does.
delete_intake /  hard delete of the catalog row, but the PDF source is flagged
delete_course    FIRST (flag_pdf_removed deletes/flags Pinecone vectors before
                 Postgres changes), so the non-negotiable order is preserved:
                 Pinecone first, then Postgres. The retired source's chunks are
                 only hard-deleted later by the existing Purge action.

Why push REPLACES CONTENT UNDER THE SAME pdf_id instead of the legacy
flag-old-then-create-new: flagging a source cascades to its LIVE chunks
immediately, so students would lose that intake's data the moment an admin
edits it, before the new chunks have been cut over. Replacing in place and
re-scraping only that id leaves the live chunks serving until the manual
cutover, whose per-source flip then retires exactly those chunks.
"""

import logging
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import courses, intake_pdf, pdf_sources, scrape_lock

logger = logging.getLogger(__name__)


class IntakeInactiveError(Exception):
    def __init__(self, intake_id: int) -> None:
        super().__init__(f"intake {intake_id!r} is inactive; reactivate it before pushing")
        self.intake_id = intake_id


class PushResult(BaseModel):
    intake: courses.Intake
    pdf_id: str
    scrape: Literal["enqueued", "busy", "deferred"]
    task_id: str | None


_SELECT_UNIVERSITY_NAME = text(
    "SELECT university_name FROM university_metadata WHERE master_university_id = :id"
)
_DELETE_INTAKE = text("DELETE FROM course_intake WHERE id = :id AND course_id = :course_id")
_DELETE_COURSE = text("DELETE FROM course WHERE id = :id AND master_university_id = :uid")


async def _university_name(engine: AsyncEngine, university_id: str) -> str:
    async with engine.connect() as conn:
        name = (await conn.execute(_SELECT_UNIVERSITY_NAME, {"id": university_id})).scalar()
    return str(name) if name else university_id


async def enqueue_scrape_many(
    redis: Redis, university_id: str, pdf_ids: list[str]
) -> tuple[Literal["enqueued", "busy"], str | None]:
    """Selective scrape of ONLY these PDFs, delta check skipped. A scrape
    already running for the university (lock held) is not an error: the
    content is saved, and the next scrape -- or the next push -- picks it up."""
    from app.worker import scrape_university  # local: worker imports the services layer

    task_id = uuid4().hex
    if not await scrape_lock.acquire(redis, university_id, task_id, kind="scrape"):
        return "busy", None
    try:
        scrape_university.apply_async(
            args=[university_id],
            kwargs={"url_ids": None, "pdf_ids": pdf_ids, "skip_delta_check": True},
            task_id=task_id,
        )
    except Exception:
        await scrape_lock.release(redis, university_id, task_id, kind="scrape")
        raise
    return "enqueued", task_id


async def _enqueue_scrape(
    redis: Redis, university_id: str, pdf_id: str
) -> tuple[Literal["enqueued", "busy"], str | None]:
    return await enqueue_scrape_many(redis, university_id, [pdf_id])


async def push_intake(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    university_id: str,
    course_id: int,
    intake_id: int,
    *,
    enqueue: bool = True,
) -> PushResult:
    """enqueue=False saves the PDF + records the push but starts no scrape: a
    refresh run pushes many intakes and enqueues ONE scrape at the end (a scrape
    per intake would collide with the per-university scrape lock)."""
    course = await courses.get_course(engine, university_id, course_id)
    intake = await courses.get_intake(engine, intake_id)
    if intake.course_id != course.id:
        raise courses.IntakeNotFoundError(intake_id)
    if intake.status != "active":
        raise IntakeInactiveError(intake_id)

    name = await _university_name(engine, university_id)
    pdf_bytes = intake_pdf.render_intake_pdf(course, intake, name)
    filename = intake_pdf.build_intake_pdf_filename(course, intake)

    replaced = None
    if intake.pushed_pdf_source_id:
        # None = the source was removed/flagged since (deactivation, manual
        # removal): never silently undone in place -- a NEW source is made.
        replaced = await pdf_sources.replace_pdf_content(
            engine, university_id, intake.pushed_pdf_source_id, filename, pdf_bytes
        )
    pdf_id = (
        replaced.pdf_id
        if replaced is not None
        else (
            await pdf_sources.save_pdf(engine, settings, university_id, filename, pdf_bytes)
        ).pdf_id
    )
    pushed = await courses.set_intake_pushed(engine, intake_id, pdf_id)
    if not enqueue:
        return PushResult(intake=pushed, pdf_id=pdf_id, scrape="deferred", task_id=None)
    state, task_id = await _enqueue_scrape(redis, university_id, pdf_id)
    return PushResult(intake=pushed, pdf_id=pdf_id, scrape=state, task_id=task_id)


async def _retire_source(
    engine: AsyncEngine, settings: Settings, redis: Redis, university_id: str, pdf_id: str | None
) -> None:
    """Flags the intake's PDF source (Pinecone-confirmed before Postgres, see
    pdf_sources.flag_pdf_removed). Already removed/missing = nothing to do."""
    if not pdf_id:
        return
    try:
        await pdf_sources.flag_pdf_removed(engine, settings, redis, university_id, pdf_id)
    except pdf_sources.PdfNotFoundError:
        pass


async def change_status(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    university_id: str,
    intake_id: int,
    status: courses.IntakeStatus,
    reason: str | None,
    actor: str | None,
) -> courses.Intake:
    intake = await courses.get_intake(engine, intake_id)
    if status == "inactive" and intake.status == "active":
        # flag first: if Pinecone/flagging fails the intake simply stays active
        await _retire_source(engine, settings, redis, university_id, intake.pushed_pdf_source_id)
    return await courses.set_intake_status(engine, intake_id, status, reason, actor=actor)


async def delete_intake(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    university_id: str,
    course_id: int,
    intake_id: int,
) -> None:
    await courses.get_course(engine, university_id, course_id)
    intake = await courses.get_intake(engine, intake_id)
    if intake.course_id != course_id:
        raise courses.IntakeNotFoundError(intake_id)
    await _retire_source(engine, settings, redis, university_id, intake.pushed_pdf_source_id)
    async with engine.begin() as conn:
        await conn.execute(_DELETE_INTAKE, {"id": intake_id, "course_id": course_id})


async def delete_course(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    university_id: str,
    course_id: int,
) -> None:
    await courses.get_course(engine, university_id, course_id)
    for intake in await courses.list_intakes(engine, university_id, course_id):
        await _retire_source(engine, settings, redis, university_id, intake.pushed_pdf_source_id)
    async with engine.begin() as conn:
        await conn.execute(_DELETE_COURSE, {"id": course_id, "uid": university_id})
