"""Push one course entry's rendered PDF into the scrape/chunk pipeline
(university_pdf_sources) -- shared by the manual "push to scrape" admin
action (app/api/routes/course_entries.py) and the auto-upload-after-
CRM-sync hook (app/services/course_entry_import.py). Lives as its own
small module rather than inside course_entries.py, which deliberately
stays free of Pinecone/settings/Redis dependencies (see that module's own
docstring) -- this is the orchestration layer sitting above it.
"""

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import course_entries, course_pdf, pdf_sources


async def push_entry_to_scrape(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    master_university_id: str,
    entry_id: int,
) -> course_entries.CourseEntry:
    """Renders this course's PDF fresh and pushes it straight into the
    scrape/chunk pipeline -- no manual download + re-upload round trip,
    which is exactly the workflow that made it easy for a stale duplicate
    to silently coexist with an updated one. If this course was already
    pushed before, that OLD pdf_source is auto-flagged removed first (same
    cascade as the manual Remove action), so a re-push always replaces
    rather than duplicates."""
    entry = await course_entries.get_course_entry(engine, master_university_id, entry_id)
    university_name = await course_entries.get_university_name(engine, master_university_id)

    if entry.pushed_pdf_source_id is not None:
        try:
            await pdf_sources.flag_pdf_removed(
                engine, settings, redis, master_university_id, entry.pushed_pdf_source_id
            )
        except pdf_sources.PdfNotFoundError:
            pass  # already removed some other way -- nothing to supersede

    pdf_bytes = course_pdf.render_course_pdf(entry, university_name)
    filename = course_pdf.build_course_pdf_filename(entry)
    new_source = await pdf_sources.save_pdf(
        engine, settings, master_university_id, filename, pdf_bytes
    )
    # Pushing to scrape is the real "I've acknowledged this course" action
    # (2026-10) -- reuses the same last_downloaded_at column/New-Updated-
    # badge logic a manual download used to drive, rather than adding a
    # second, parallel acknowledgment concept.
    await course_entries.mark_course_downloaded(engine, master_university_id, entry_id)
    return await course_entries.set_pushed_pdf_source(
        engine, master_university_id, entry_id, new_source.pdf_id
    )
