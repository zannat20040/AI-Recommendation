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
from app.services.server_resources import ServerResources, get_server_resources
from app.worker import celery_app, run_embedding_migration_task

router = APIRouter(prefix="/embedding-migration", tags=["embedding-migration"])

_RUNNING_LOCK_KEY = "embedding_migration:running"
_RUNNING_LOCK_TTL_SECONDS = 1800  # generous ceiling for ~1600 real rows; self-expires
# if a run crashes without clearing it, rather than permanently blocking retries.

# Own dedicated permission keys (migration 6babe324d7f8), not reused from
# universities:read/write -- real request, 2026-10: the admin had no way
# to grant someone Maintenance access specifically without also granting
# full university management, or to revoke it without taking that away
# too. Same reasoning as course_entries:*/scrape_activity:read's own keys.
_write = require_permission("maintenance:write")


class EmbeddingMigrationEnqueueResponse(BaseModel):
    task_id: str


class EmbeddingMigrationCurrentResponse(BaseModel):
    task_id: str | None  # non-null = a run is in progress right now


class EmbeddingMigrationCancelResponse(BaseModel):
    cancelled_task_id: str | None  # null = nothing was in progress to cancel


async def _acquire_running_lock(redis: Redis, task_id: str) -> bool:
    return bool(await redis.set(_RUNNING_LOCK_KEY, task_id, nx=True, ex=_RUNNING_LOCK_TTL_SECONDS))


@router.get("/current", response_model=EmbeddingMigrationCurrentResponse)
async def get_current_embedding_migration(
    request: Request,
    user: AdminUser = Depends(require_permission("maintenance:read")),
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


@router.get("/server-resources", response_model=ServerResources)
async def get_embedding_migration_server_resources(
    user: AdminUser = Depends(require_permission("maintenance:read")),
) -> ServerResources:
    """Real, live RAM/disk headroom on THIS exact container (the same one
    the Celery worker runs in) -- so an admin without SSH or a Dokploy
    dashboard can still answer "would self-hosting an embedding model fit
    here?" from inside the admin panel itself."""
    return get_server_resources()


@router.post("/cancel", response_model=EmbeddingMigrationCancelResponse)
async def cancel_embedding_migration(
    request: Request,
    user: AdminUser = Depends(_write),
) -> EmbeddingMigrationCancelResponse:
    """Real incident (2026-10): a run got genuinely wedged and occupied
    this project's single (--pool=solo) worker process for 2+ hours,
    silently blocking every task enqueued after it -- with no SSH/Dokploy
    access, the admin had no way to recover except asking me to redeploy
    repeatedly. Clears the running-lock immediately (so a fresh run can
    start right away) and asks Celery to revoke/terminate the task.

    Real follow-up, same incident: the first version of this endpoint had
    revoke(terminate=True) do nothing useful, because Celery only honors
    terminate under the prefork/eventlet pools, never solo -- the
    original task kept running regardless, so every subsequent run just
    queued silently behind it again. run_embedding_migration_task now
    runs on its own dedicated queue/worker (see worker.py's own comment,
    celery-worker-migration in docker-compose.prod.yml, --pool=prefork)
    specifically so terminate here actually works. The task's own hard
    SIGALRM deadline (worker.py, MIGRATION_HARD_DEADLINE_SECONDS) remains
    as a second, independent guarantee either way."""
    clients = request.app.state.clients
    raw_task_id = await clients.redis.get(_RUNNING_LOCK_KEY)
    task_id = raw_task_id.decode() if isinstance(raw_task_id, bytes) else raw_task_id
    if task_id:
        celery_app.control.revoke(task_id, terminate=True, signal="SIGKILL")
    await clients.redis.delete(_RUNNING_LOCK_KEY)
    await activity_service.log_action(
        clients.engine,
        user.user_id,
        "embedding_migration_cancelled",
        detail=f"task_id={task_id}" if task_id else "no run was in progress",
    )
    return EmbeddingMigrationCancelResponse(cancelled_task_id=task_id)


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
    regardless (?force=true on this route).

    Real gap found live (2026-10): a plain 500 with no detail reached the
    UI from this route with nothing logged anywhere -- no SSH/Dokploy
    access meant no way to see the real exception. Everything below the
    lock acquisition is now wrapped so a real failure here is ALWAYS
    visible in the Activity log, same principle as the task's own
    error-visibility fix (worker.py, "first error:" in its finished log)."""
    clients = request.app.state.clients
    task_id = uuid4().hex
    if not await _acquire_running_lock(clients.redis, task_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an embedding migration run is already in progress"
        )
    try:
        run_embedding_migration_task.apply_async(args=[user.user_id, force], task_id=task_id)
        await activity_service.log_action(
            clients.engine,
            user.user_id,
            "embedding_migration_started",
            detail="force=true" if force else None,
        )
    except Exception as exc:
        await clients.redis.delete(_RUNNING_LOCK_KEY)
        await activity_service.log_action(
            clients.engine,
            user.user_id,
            "embedding_migration_failed_to_start",
            detail=f"{type(exc).__name__}: {exc}"[:500],
        )
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"could not start the migration: {type(exc).__name__}: {exc}",
        ) from exc
    return EmbeddingMigrationEnqueueResponse(task_id=task_id)
