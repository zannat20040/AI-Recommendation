"""One-off admin action (2026-10 Pinecone embedding-quota incident -- see
app/services/embedding_migration.py's own docstring): re-embeds every
university chunk / alumni story / approved-corpus text via Gemini and
upserts it back into Pinecone. Enqueue + poll GET /tasks/{task_id}, same
pattern as Scrape/Cutover/Purge -- this touches ~1600 real rows across 3
Pinecone indexes, long enough to be a background task, not a blocking
request.

A plain Redis SET-NX guard (not scrape_lock.py's per-university lock
machinery -- this action isn't university-scoped) stops a double-click
from running two migrations over the same rows at once; it self-expires
so a crashed run never permanently blocks a retry. The lock's VALUE is the
real task_id (not a bare "1") specifically so GET /current below can hand
it back to a browser that refreshed mid-run -- this is Redis-backed, not
per-browser localStorage, so it resumes correctly even from a different
browser/device than the one that started the run.
"""

from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from redis.asyncio import Redis

from app.core.admin_auth import AdminUser, require_permission
from app.services import activity as activity_service
from app.worker import run_embedding_migration_task

router = APIRouter(prefix="/embedding-migration", tags=["embedding-migration"])

_RUNNING_LOCK_KEY = "embedding_migration:running"
_RUNNING_LOCK_TTL_SECONDS = 1800  # generous ceiling for ~1600 real rows; self-expires
# if a run crashes without clearing it, rather than permanently blocking retries.

_write = require_permission("universities:write")


class EmbeddingMigrationEnqueueResponse(BaseModel):
    task_id: str


class EmbeddingMigrationCurrentResponse(BaseModel):
    task_id: str | None  # non-null = a run is in progress right now


async def _acquire_running_lock(redis: Redis, task_id: str) -> bool:
    return bool(await redis.set(_RUNNING_LOCK_KEY, task_id, nx=True, ex=_RUNNING_LOCK_TTL_SECONDS))


@router.get("/current", response_model=EmbeddingMigrationCurrentResponse)
async def get_current_embedding_migration(
    request: Request,
    user: AdminUser = Depends(require_permission("universities:read")),
) -> EmbeddingMigrationCurrentResponse:
    """Lets the Maintenance page resume showing progress after a refresh
    (or from a different browser/tab entirely) instead of silently
    forgetting a run is in progress -- the page has no other way to learn
    the task_id of a run it didn't itself just start."""
    clients = request.app.state.clients
    task_id = await clients.redis.get(_RUNNING_LOCK_KEY)
    return EmbeddingMigrationCurrentResponse(
        task_id=task_id.decode() if isinstance(task_id, bytes) else task_id
    )


@router.post(
    "/run",
    response_model=EmbeddingMigrationEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def run_embedding_migration(
    request: Request,
    force: bool = False,
    user: AdminUser = Depends(_write),
) -> EmbeddingMigrationEnqueueResponse:
    """force=False (default): skips any row already confirmed migrated to
    Gemini -- a re-run only touches what's still missing/orphaned, so it
    doesn't re-burn Gemini calls on rows an earlier run already finished.
    force=true is an explicit opt-in to reprocess everything eligible
    regardless (?force=true on this route)."""
    clients = request.app.state.clients
    task_id = uuid4().hex
    if not await _acquire_running_lock(clients.redis, task_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an embedding migration run is already in progress"
        )
    run_embedding_migration_task.apply_async(args=[user.user_id, force], task_id=task_id)
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "embedding_migration_started",
        detail="force=true" if force else None,
    )
    return EmbeddingMigrationEnqueueResponse(task_id=task_id)
