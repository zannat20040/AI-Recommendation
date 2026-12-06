"""Admin API for the intake-based course catalog (docs/adr-intake-based-courses.md).

Reuses the existing course_entries:read / course_entries:write permission
keys (no RBAC migration): the same people who manage course data sheets
manage this. Every list endpoint is paginated and returns summaries only,
so the admin page stays light for universities with hundreds of courses.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.services import courses as courses_service
from app.services import intake_push, intake_rewrite, refresh_engine, universities
from app.services.courses import (
    Course,
    CourseAlreadyExistsError,
    CourseCreate,
    CourseNotFoundError,
    CoursePage,
    CourseUpdate,
    Intake,
    IntakeAlreadyExistsError,
    IntakeCreate,
    IntakeData,
    IntakeHistoryEntry,
    IntakeNotFoundError,
    IntakeStatusChange,
    ReactivationNeedsFreshDataError,
)
from app.services.llm import LLMRateLimitError, get_structured_llm
from app.services.pdf_sources import InvalidPdfError, PdfTooLargeError
from app.services.universities import UniversityNotFoundError

router = APIRouter(prefix="/universities/{university_id}/courses", tags=["courses"])

_read = Depends(require_permission("course_entries:read"))
_write_user = Depends(require_permission("course_entries:write"))
_delete_user = Depends(require_permission("course_entries:delete"))


class CourseDetail(BaseModel):
    course: Course
    intakes: list[Intake]


async def _intake_in_course(request: Request, university_id: str, course_id: int, intake_id: int):
    """404 unless the intake really belongs to this course AND this
    university -- an id from another course/university must never resolve."""
    engine = request.app.state.clients.engine
    try:
        await courses_service.get_course(engine, university_id, course_id)
        intake = await courses_service.get_intake(engine, intake_id)
    except (CourseNotFoundError, IntakeNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if intake.course_id != course_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"intake {intake_id!r} not in this course")
    return intake


@router.get("", response_model=CoursePage, dependencies=[_read])
async def list_courses(
    request: Request,
    university_id: str,
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> CoursePage:
    return await courses_service.list_courses(
        request.app.state.clients.engine, university_id, q=q, limit=limit, offset=offset
    )


@router.post("", response_model=Course, status_code=status.HTTP_201_CREATED)
async def create_course(
    request: Request,
    university_id: str,
    payload: CourseCreate,
    user: AdminUser = _write_user,
) -> Course:
    engine = request.app.state.clients.engine
    try:
        course = await courses_service.create_course(engine, university_id, payload)
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except CourseAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_created",
        entity_type="university",
        entity_id=university_id,
        detail=course.course_name,
    )
    return course


class FromTextRequest(BaseModel):
    """The course fields as before, plus ONE text with all the intakes together."""

    course_name: str = Field(min_length=1, max_length=255)
    degree_level: str = Field(default="", max_length=100)
    campus: str = Field(default="", max_length=255)
    study_mode: str = Field(default="", max_length=100)
    duration: str = Field(default="", max_length=100)
    text: str = Field(min_length=100, max_length=120_000)
    source_url: str | None = Field(default=None, max_length=500)


@router.post("/from-text", response_model=refresh_engine.TextImportResult)
async def create_from_text(
    request: Request, university_id: str, payload: FromTextRequest, user: AdminUser = _write_user
) -> refresh_engine.TextImportResult:
    """Add course manually: the pasted text (all intakes together) is read by the same
    AI extraction as a website page, so intakes are separated and an existing course is
    updated rather than duplicated."""
    engine = request.app.state.clients.engine
    if not await universities.university_exists(engine, university_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"university {university_id!r} not found")
    try:
        return await refresh_engine.add_from_text(
            engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            get_structured_llm(request.app.state.settings),
            university_id,
            payload.text,
            source_url=payload.source_url,
            course_info={
                "course_name": payload.course_name,
                "degree_level": payload.degree_level,
                "campus": payload.campus,
                "study_mode": payload.study_mode,
                "duration": payload.duration,
            },
            actor=user.user_id,
        )
    except LLMRateLimitError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The AI is busy or out of quota; try again later."
        ) from exc


@router.get("/{course_id}", response_model=CourseDetail, dependencies=[_read])
async def get_course(request: Request, university_id: str, course_id: int) -> CourseDetail:
    engine = request.app.state.clients.engine
    try:
        course = await courses_service.get_course(engine, university_id, course_id)
    except CourseNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    intakes = await courses_service.list_intakes(engine, university_id, course_id)
    return CourseDetail(course=course, intakes=intakes)


@router.put("/{course_id}", response_model=Course)
async def update_course(
    request: Request,
    university_id: str,
    course_id: int,
    payload: CourseUpdate,
    user: AdminUser = _write_user,
) -> Course:
    engine = request.app.state.clients.engine
    try:
        course = await courses_service.update_course(engine, university_id, course_id, payload)
    except CourseNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except CourseAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_updated",
        entity_type="university",
        entity_id=university_id,
        detail=course.course_name,
    )
    return course


@router.post("/{course_id}/intakes", response_model=Intake, status_code=status.HTTP_201_CREATED)
async def create_intake(
    request: Request,
    university_id: str,
    course_id: int,
    payload: IntakeCreate,
    user: AdminUser = _write_user,
) -> Intake:
    engine = request.app.state.clients.engine
    try:
        return await courses_service.create_intake(
            engine, university_id, course_id, payload, actor=user.user_id
        )
    except CourseNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except IntakeAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.put("/{course_id}/intakes/{intake_id}/data", response_model=Intake)
async def update_intake_data(
    request: Request,
    university_id: str,
    course_id: int,
    intake_id: int,
    payload: IntakeData,
    user: AdminUser = _write_user,
) -> Intake:
    await _intake_in_course(request, university_id, course_id, intake_id)
    return await courses_service.update_intake_data(
        request.app.state.clients.engine, intake_id, payload, actor=user.user_id
    )


@router.post(
    "/{course_id}/intakes/{intake_id}/rewrite", response_model=intake_rewrite.RewriteResult
)
async def rewrite_intake_text(
    request: Request,
    university_id: str,
    course_id: int,
    intake_id: int,
    payload: IntakeData,
    user: AdminUser = _write_user,
) -> intake_rewrite.RewriteResult:
    """AI-polishes the typed paragraphs (the body = the editor's current, maybe
    unsaved, text). Returns the result for review; nothing is saved."""
    intake = await _intake_in_course(request, university_id, course_id, intake_id)
    try:
        return await intake_rewrite.rewrite_intake(
            get_structured_llm(request.app.state.settings), payload, intake.label
        )
    except LLMRateLimitError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The AI is busy or out of quota; try again later."
        ) from exc


@router.put("/{course_id}/intakes/{intake_id}/status", response_model=Intake)
async def set_intake_status(
    request: Request,
    university_id: str,
    course_id: int,
    intake_id: int,
    payload: IntakeStatusChange,
    user: AdminUser = _write_user,
) -> Intake:
    await _intake_in_course(request, university_id, course_id, intake_id)
    try:
        return await intake_push.change_status(
            request.app.state.clients.engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            university_id,
            intake_id,
            payload.status,
            payload.reason,
            user.user_id,
        )
    except ReactivationNeedsFreshDataError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get(
    "/{course_id}/intakes/{intake_id}/history",
    response_model=list[IntakeHistoryEntry],
    dependencies=[_read],
)
async def intake_history(
    request: Request, university_id: str, course_id: int, intake_id: int
) -> list[IntakeHistoryEntry]:
    await _intake_in_course(request, university_id, course_id, intake_id)
    return await courses_service.list_intake_history(request.app.state.clients.engine, intake_id)


@router.post("/{course_id}/intakes/{intake_id}/push", response_model=intake_push.PushResult)
async def push_intake(
    request: Request,
    university_id: str,
    course_id: int,
    intake_id: int,
    user: AdminUser = _write_user,
) -> intake_push.PushResult:
    """Renders this intake's PDF into its own pdf_source and scrapes just that
    source into STAGING chunks. Nothing reaches students until the manual
    cutover. `scrape: "busy"` = the content is saved but another scrape of
    this university is running; push again (or scrape) when it finishes."""
    await _intake_in_course(request, university_id, course_id, intake_id)
    engine = request.app.state.clients.engine
    try:
        result = await intake_push.push_intake(
            engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            university_id,
            course_id,
            intake_id,
        )
    except intake_push.IntakeInactiveError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (InvalidPdfError, PdfTooLargeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_intake_pushed",
        entity_type="university",
        entity_id=university_id,
        detail=f"{course_id}/{intake_id}",
    )
    return result


@router.delete("/{course_id}/intakes/{intake_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_intake(
    request: Request,
    university_id: str,
    course_id: int,
    intake_id: int,
    user: AdminUser = _delete_user,
) -> None:
    """Hard delete of the catalog row. Its PDF source is flagged first (Pinecone
    before Postgres); the retired chunks are only hard-deleted by Purge. To
    merely stop an intake being offered, set it inactive instead."""
    await _intake_in_course(request, university_id, course_id, intake_id)
    engine = request.app.state.clients.engine
    await intake_push.delete_intake(
        engine,
        request.app.state.settings,
        request.app.state.clients.redis,
        university_id,
        course_id,
        intake_id,
    )
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_intake_deleted",
        entity_type="university",
        entity_id=university_id,
        detail=f"{course_id}/{intake_id}",
    )


@router.delete("/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_course(
    request: Request,
    university_id: str,
    course_id: int,
    user: AdminUser = _delete_user,
) -> None:
    engine = request.app.state.clients.engine
    try:
        await intake_push.delete_course(
            engine,
            request.app.state.settings,
            request.app.state.clients.redis,
            university_id,
            course_id,
        )
    except CourseNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await activity_service.log_action(
        engine,
        user.user_id,
        "course_deleted",
        entity_type="university",
        entity_id=university_id,
        detail=str(course_id),
    )
