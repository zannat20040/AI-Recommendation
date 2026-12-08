import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import (
    activity,
    admin_auth,
    admin_management,
    admin_roles,
    alumni,
    course_intakes,
    course_refresh,
    courses,
    files,
    health,
    matching,
    old_data,
    pdfs,
    sidebar,
    student_submissions,
    tasks,
    universities,
    widget,
)
from app.core.clients import lifespan_clients
from app.core.config import get_settings, validate_production_config
from app.services.matching_retrieval import warm_matching


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.environment == "production":
        validate_production_config(settings)
    async with lifespan_clients(settings) as clients:
        app.state.settings = settings
        app.state.clients = clients
        warmup = (
            asyncio.create_task(warm_matching(settings))
            if settings.matching_warmup_enabled
            else None
        )
        try:
            yield
        finally:
            if warmup is not None:
                warmup.cancel()


app = FastAPI(title="ShabujGlobal AI University Recommendation API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().admin_cors_origins.split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(health.router)
app.include_router(admin_auth.router)
app.include_router(admin_management.router)
app.include_router(admin_roles.router)
app.include_router(tasks.router)
app.include_router(universities.router)
app.include_router(old_data.router)
app.include_router(pdfs.router)
app.include_router(courses.router)
app.include_router(course_refresh.router)
app.include_router(course_intakes.router)
app.include_router(alumni.router)
app.include_router(widget.router)
app.include_router(matching.router)
app.include_router(student_submissions.crm_router)
app.include_router(student_submissions.submissions_router)
app.include_router(student_submissions.admin_submissions_router)
app.include_router(files.router)
app.include_router(activity.router)
app.include_router(sidebar.router)
