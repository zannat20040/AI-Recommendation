from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import alumni, health, pdfs, universities, widget
from app.core.clients import lifespan_clients
from app.core.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    async with lifespan_clients(settings) as clients:
        app.state.settings = settings
        app.state.clients = clients
        yield


app = FastAPI(title="ShabujGlobal AI University Recommendation API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().admin_cors_origins.split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(health.router)
app.include_router(universities.router)
app.include_router(pdfs.router)
app.include_router(alumni.router)
app.include_router(widget.router)
