import logging
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import course_entries as course_entries_service
from app.services import course_pdf, scrape_lock
from app.services import pdf_sources as pdf_sources_service
from app.services.course_entries import (
    CourseEntry,
    CourseEntryFields,
    CourseEntryNotFoundError,
    CoursePdfSummary,
)
from app.services.course_pdf import TooManyCoursesForZipError
from app.services.universities import UniversityNotFoundError
from app.worker import scrape_university

logger = logging.getLogger(__name__)

# Course entries have their OWN permission keys (course_entries:read/write),
# deliberately separate from universities:read/write -- the whole point of
# the standalone /course-entries admin page is to let a future narrow
# data-entry-only role manage course data sheets WITHOUT also getting
# scrape/PDF-upload/delete/purge access that universities:write carries.
router = APIRouter(prefix="/universities/{university_id}/course-entries", tags=["course-entries"])

_read = Depends(require_permission("course_entries:read"))
_write = Depends(require_permission("course_entries:write"))

# A second, separate router (no {university_id} in its prefix) for the
# standalone page's own university picker -- kept in this same module since
# it's still squarely "course entries" concerns, just not scoped to one
# university. Registered independently in main.py.
picker_router = APIRouter(prefix="/course-entries", tags=["course-entries"])


class UniversityOption(BaseModel):
    master_university_id: str
    university_name: str
    course_pdf_status: str
    course_pdf_downloaded: bool
    course_entry_count: int
    new_course_count: int


@picker_router.get("", response_model=list[UniversityOption], dependencies=[_read])
async def list_universities_for_picker(request: Request) -> list[UniversityOption]:
    """Deliberately NOT listUniversities()/overview.list_universities --
    that call requires universities:read and returns per-university chunk
    counts, pending-field counts, etc. a course-entries-only role has no
    business seeing. This is the minimal id+name a picker needs."""
    rows = await course_entries_service.list_universities_for_picker(
        request.app.state.clients.engine
    )
    return [UniversityOption(**row) for row in rows]


def _content_disposition(filename: str) -> str:
    """Plain filename= alone breaks (UnicodeEncodeError from Starlette's
    latin-1 header encoding) the moment a university/course name has a
    non-Latin-1 character -- university_name is unrestricted free text,
    so both an ASCII fallback and the RFC 5987 filename* form are set."""
    ascii_fallback = filename.encode("ascii", "replace").decode("ascii").replace('"', "'")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"


@router.get("", response_model=list[CourseEntry], dependencies=[_read])
async def list_course_entries(request: Request, university_id: str) -> list[CourseEntry]:
    return await course_entries_service.list_course_entries(
        request.app.state.clients.engine, university_id
    )


@router.post("", response_model=CourseEntry, status_code=status.HTTP_201_CREATED)
async def create_course_entry(
    request: Request,
    university_id: str,
    fields: CourseEntryFields,
    user: AdminUser = Depends(require_permission("course_entries:write")),
) -> CourseEntry:
    try:
        entry = await course_entries_service.create_course_entry(
            request.app.state.clients.engine, university_id, fields
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "course_entry_created",
        entity_type="university",
        entity_id=university_id,
        detail=entry.course_name,
    )
    return entry


async def _auto_sync_pushed_pdf(request: Request, university_id: str, entry: CourseEntry) -> None:
    """Best-effort, edit-only auto-sync for a course already pushed to the
    scrape pipeline (entry.pushed_pdf_source_id set) -- manual "Add
    course" and a course never pushed at all are deliberately untouched
    (see push_course_to_scrape/the bulk push action for the only way a
    course starts being tracked here). Never raises: this is a side
    effect of saving an edit, not something that should fail the edit
    itself if the scrape pipeline is briefly unavailable or busy.

    Replaces the pushed PDF's content IN PLACE (pdf_sources.
    replace_pdf_content, same pdf_id -- see its own docstring for why
    this is safe) rather than the flag-old-create-new pattern a manual
    (re-)push uses, then enqueues a selective scrape of just that one
    PDF -- isolated from every other source, so it can never reintroduce
    the multi-PDF-averaging problem a batch scrape has. If the PDF was
    manually removed (replace_pdf_content returns None) or a scrape is
    already running for this university, this quietly does nothing --
    a manual removal is respected, not silently undone by an unrelated
    edit, and a busy scrape lock just means the next scrape (manual or
    the next edit) picks up this fresh content instead.
    """
    if entry.pushed_pdf_source_id is None:
        return
    engine = request.app.state.clients.engine
    redis = request.app.state.clients.redis
    try:
        university_name = await course_entries_service.get_university_name(engine, university_id)
        pdf_bytes = course_pdf.render_course_pdf(entry, university_name)
        filename = course_pdf.build_course_pdf_filename(entry)
        replaced = await pdf_sources_service.replace_pdf_content(
            engine, university_id, entry.pushed_pdf_source_id, filename, pdf_bytes
        )
        if replaced is None:
            return  # manually removed -- leave it alone, per the agreed design
        task_id = uuid4().hex
        if not await scrape_lock.acquire(redis, university_id, task_id, kind="scrape"):
            return  # a scrape is already running -- the next one will pick this up
        try:
            scrape_university.apply_async(
                args=[university_id],
                kwargs={"url_ids": None, "pdf_ids": [entry.pushed_pdf_source_id]},
                task_id=task_id,
            )
        except Exception:
            await scrape_lock.release(redis, university_id, task_id, kind="scrape")
            raise
    except Exception:  # noqa: BLE001 -- best-effort side effect, must never fail the edit itself
        logger.warning(
            "auto-sync of pushed PDF failed for course entry %s (university %s)",
            entry.id,
            university_id,
            exc_info=True,
        )


@router.put("/{entry_id}", response_model=CourseEntry)
async def update_course_entry(
    request: Request,
    university_id: str,
    entry_id: int,
    fields: CourseEntryFields,
    user: AdminUser = Depends(require_permission("course_entries:write")),
) -> CourseEntry:
    try:
        entry = await course_entries_service.update_course_entry(
            request.app.state.clients.engine, university_id, entry_id, fields
        )
    except CourseEntryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await _auto_sync_pushed_pdf(request, university_id, entry)
    await activity_service.log_action(
        request.app.state.clients.engine,
        user.user_id,
        "course_entry_updated",
        entity_type="university",
        entity_id=university_id,
        detail=entry.course_name,
    )
    return entry


class DownloadedPatch(BaseModel):
    downloaded: bool


@router.patch("/downloaded", response_model=CoursePdfSummary, dependencies=[_write])
async def set_downloaded(
    request: Request, university_id: str, payload: DownloadedPatch
) -> CoursePdfSummary:
    """Shared, university-level marker -- not per-user. `status` itself is
    no longer settable here at all (fully-automatic design, 2026-09-26):
    it's always course_entries_service.compute_university_course_pdf_status
    over the CURRENT course data, recomputed on every create/update/delete,
    never a manual override."""
    try:
        return await course_entries_service.set_downloaded(
            request.app.state.clients.engine, university_id, payload.downloaded
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


class DeleteCourseEntryResponse(BaseModel):
    # True when this course's PDF had been pushed to the scrape pipeline
    # and its university_pdf_sources row was just flagged removed as a
    # result -- a real, non-negotiable "flag first, Purge hard-deletes"
    # design (docs/roadmap.md §9.2), so this delete alone does NOT yet
    # remove that content from Pinecone/Postgres. The frontend uses this
    # to decide whether to follow up with a real Purge call so "delete"
    # actually means no trace left behind, not just "flagged and still
    # live until someone remembers to clean up."
    pdf_source_flagged: bool


@router.delete("/{entry_id}", response_model=DeleteCourseEntryResponse)
async def delete_course_entry(
    request: Request,
    university_id: str,
    entry_id: int,
    user: AdminUser = Depends(require_permission("course_entries:delete")),
) -> DeleteCourseEntryResponse:
    """Hard delete for the row's own fields -- confirmed design. But if this
    course's PDF was ever pushed to the scrape pipeline
    (pushed_pdf_source_id), that university_pdf_sources row is flagged
    removed too, so a deleted course never leaves stale content live in
    Pinecone forever.

    course_entries:delete (2026-10), not course_entries:write -- delete
    must stay admin-only even if :write is ever granted to a narrower
    data-entry role later."""
    engine = request.app.state.clients.engine
    try:
        # fetched first so the activity log can name the deleted course,
        # and so pushed_pdf_source_id is available for the cascade below --
        # delete_course_entry itself only returns that one id, not the row.
        entry = await course_entries_service.get_course_entry(engine, university_id, entry_id)
        await course_entries_service.delete_course_entry(engine, university_id, entry_id)
    except CourseEntryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    pdf_source_flagged = False
    if entry.pushed_pdf_source_id is not None:
        try:
            await pdf_sources_service.flag_pdf_removed(
                engine,
                request.app.state.settings,
                request.app.state.clients.redis,
                university_id,
                entry.pushed_pdf_source_id,
            )
            pdf_source_flagged = True
        except pdf_sources_service.PdfNotFoundError:
            # Already removed some other way (e.g. an admin manually
            # removed it) -- nothing left to cascade, not an error here.
            pass
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_entry_deleted",
        entity_type="university",
        entity_id=university_id,
        detail=entry.course_name,
    )
    return DeleteCourseEntryResponse(pdf_source_flagged=pdf_source_flagged)


@router.get("/{entry_id}/pdf", dependencies=[_read])
async def download_course_pdf(request: Request, university_id: str, entry_id: int) -> Response:
    """Always rendered fresh from the current row -- never cached or
    stored, so an edit is reflected on the very next download."""
    engine = request.app.state.clients.engine
    try:
        entry = await course_entries_service.get_course_entry(engine, university_id, entry_id)
        university_name = await course_entries_service.get_university_name(engine, university_id)
    except CourseEntryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    pdf_bytes = course_pdf.render_course_pdf(entry, university_name)
    filename = course_pdf.build_course_pdf_filename(entry)
    await course_entries_service.mark_course_downloaded(engine, university_id, entry_id)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": _content_disposition(filename)},
    )


@router.post("/{entry_id}/push-to-scrape", response_model=CourseEntry, dependencies=[_write])
async def push_course_to_scrape(request: Request, university_id: str, entry_id: int) -> CourseEntry:
    """Renders this course's PDF fresh and pushes it straight into the
    scrape/chunk pipeline (university_pdf_sources) -- no manual download +
    re-upload round trip, which is exactly the workflow that made it easy
    for a stale duplicate to silently coexist with an updated one. If this
    course was already pushed before, that OLD pdf_source is auto-flagged
    removed first (same cascade as the manual Remove action), so a re-push
    always replaces rather than duplicates."""
    engine = request.app.state.clients.engine
    settings = request.app.state.settings
    redis = request.app.state.clients.redis
    try:
        entry = await course_entries_service.get_course_entry(engine, university_id, entry_id)
        university_name = await course_entries_service.get_university_name(engine, university_id)
    except CourseEntryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    if entry.pushed_pdf_source_id is not None:
        try:
            await pdf_sources_service.flag_pdf_removed(
                engine, settings, redis, university_id, entry.pushed_pdf_source_id
            )
        except pdf_sources_service.PdfNotFoundError:
            pass  # already removed some other way -- nothing to supersede

    pdf_bytes = course_pdf.render_course_pdf(entry, university_name)
    filename = course_pdf.build_course_pdf_filename(entry)
    new_source = await pdf_sources_service.save_pdf(
        engine, settings, university_id, filename, pdf_bytes
    )
    # Pushing to scrape is now the real "I've acknowledged this course"
    # action (2026-10, since the manual-download buttons this originally
    # tracked are gone from the UI) -- reuses the same last_downloaded_at
    # column/New-Updated-badge logic a manual download used to drive,
    # rather than adding a second, parallel acknowledgment concept.
    await course_entries_service.mark_course_downloaded(engine, university_id, entry_id)
    return await course_entries_service.set_pushed_pdf_source(
        engine, university_id, entry_id, new_source.pdf_id
    )


@router.get("/pending-removal", response_model=list[CourseEntry], dependencies=[_read])
async def list_pending_removal(request: Request, university_id: str) -> list[CourseEntry]:
    """CRM-sourced courses a sync no longer listed -- flagged for a human
    to confirm (DELETE the entry, same as any other delete) or dismiss
    (this course is still real, the sync/CRM was wrong)."""
    return await course_entries_service.list_pending_removal(
        request.app.state.clients.engine, university_id
    )


@router.post("/{entry_id}/dismiss-removal", response_model=CourseEntry, dependencies=[_write])
async def dismiss_removal(request: Request, university_id: str, entry_id: int) -> CourseEntry:
    try:
        return await course_entries_service.dismiss_pending_removal(
            request.app.state.clients.engine, university_id, entry_id
        )
    except CourseEntryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/zip", dependencies=[_read])
async def download_courses_zip(request: Request, university_id: str) -> Response:
    """All of a university's courses, bundled flat (no sub-folders) into
    one in-memory ZIP, every PDF rendered fresh from current data."""
    engine = request.app.state.clients.engine
    try:
        entries = await course_entries_service.list_course_entries(engine, university_id)
        university_name = await course_entries_service.get_university_name(engine, university_id)
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    try:
        zip_bytes = course_pdf.render_courses_zip(entries, university_name)
    except TooManyCoursesForZipError as exc:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) from exc

    await course_entries_service.mark_courses_downloaded_bulk(engine, university_id)
    filename = course_pdf.build_course_zip_filename(university_name)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": _content_disposition(filename)},
    )
