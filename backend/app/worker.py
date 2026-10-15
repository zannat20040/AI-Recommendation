"""Celery worker: `celery -A app.worker.celery_app worker` (or `make worker`).

Tasks are sync Celery entrypoints that run the async service pipeline via
asyncio.run with a per-task engine — the FastAPI lifespan clients are not
available in the worker process.
"""

import asyncio
import contextlib
import signal
from pathlib import Path
from typing import Any

from celery import Celery
from celery.result import AsyncResult
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import (
    activity,
    admin_actions,
    alumni_intake,
    cutover,
    embedding_migration,
    report_delivery,
    scrape_lock,
    scrape_progress,
    scraping,
    upload_status,
)

celery_app = Celery(
    "ai_recom",
    broker=get_settings().redis_url,
    backend=get_settings().redis_url,
)
celery_app.conf.task_track_started = True

_TERMINAL_STATES = {"SUCCESS", "FAILURE", "REVOKED"}
_INSPECT_TIMEOUT_SECONDS = 2.0

# Lock-renewal heartbeat (scrape_lock.renew_locks_periodically) lives in
# app.services.scrape_lock, not here -- a plain service-module function so
# any future caller can reuse it without importing this worker module.


def task_is_alive(task_id: str) -> bool:
    """Whether a task could still be running (used to spot stale locks).

    Dead means provably so: the task finished (terminal state), or it STARTED
    but a worker that REPLIED to inspect doesn't have it active/reserved —
    the worker died mid-task (task_track_started is on, so STARTED is
    recorded durably).

    Silence is never death: a busy solo-pool worker cannot answer inspect
    broadcasts while it runs a task, so "no worker replied" is inconclusive
    and the task is assumed alive — a lock must never be stolen from a task
    that could still be running. Likewise a PENDING task counts as alive: it
    may still be queued waiting for a worker.
    """
    state = AsyncResult(task_id, app=celery_app).state
    if state in _TERMINAL_STATES:
        return False
    inspect = celery_app.control.inspect(timeout=_INSPECT_TIMEOUT_SECONDS)
    snapshots = [inspect.active(), inspect.reserved()]
    if all(snapshot is None for snapshot in snapshots):
        return True  # nobody replied — inconclusive, assume alive
    for snapshot in snapshots:
        for tasks in (snapshot or {}).values():
            if any(task.get("id") == task_id for task in tasks):
                return True
    return state != "STARTED"


async def _run_scrape_with_fresh_engine(
    master_university_id: str,
    task_id: str,
    url_ids: list[int] | None,
    pdf_ids: list[str] | None,
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(redis, master_university_id, task_id, ("scrape",))
    )
    scrape_type = "selective" if (url_ids is not None or pdf_ids is not None) else "full"
    await scrape_progress.start_run(engine, master_university_id, task_id, scrape_type)
    try:
        report = await scraping.run_scrape(
            engine,
            settings,
            master_university_id,
            url_ids=url_ids,
            pdf_ids=pdf_ids,
            task_id=task_id,
        )
        await scrape_progress.finish_run(engine, task_id, "success", result=report.model_dump())
        return report.model_dump()
    except Exception as exc:
        await scrape_progress.finish_run(engine, task_id, "failed", error=str(exc)[:2000])
        raise
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # success or failure, the scrape lock must not outlive the task
        try:
            await scrape_lock.release(redis, master_university_id, task_id)
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="scrape_university", bind=True)
def scrape_university(
    self: Any,
    master_university_id: str,
    url_ids: list[int] | None = None,
    pdf_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Scrape sources, stage chunks + embeddings, stage the metadata delta.

    url_ids/pdf_ids narrow the run to specific sources (per-item
    re-scrape); both None = full scrape of every active source.
    """
    return asyncio.run(
        _run_scrape_with_fresh_engine(master_university_id, self.request.id, url_ids, pdf_ids)
    )


async def _run_cutover_with_fresh_engine(
    master_university_id: str, task_id: str, verify_consistency: bool
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        report = await cutover.run_cutover(
            engine, settings, redis, master_university_id, verify_consistency=verify_consistency
        )
        return report.model_dump()
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # success or failure, neither lock may outlive the task; the endpoint
        # took both (cutover + scrape) under this task id before enqueueing
        try:
            await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
            await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="cutover_university", bind=True)
def cutover_university(
    self: Any, master_university_id: str, verify_consistency: bool = False
) -> dict[str, Any]:
    """Atomically promote staging chunks (staging→scraped, scraped→flagged) and
    the newest staged metadata delta to the live row — one transaction.

    verify_consistency is set by the enqueue endpoint when it took over a
    stale lock from a dead task: a run died mid-flip, so PG-vs-Pinecone drift
    is possible and must be healed (or reported) before flipping again.
    """
    return asyncio.run(
        _run_cutover_with_fresh_engine(master_university_id, self.request.id, verify_consistency)
    )


async def _run_purge_with_fresh_engine(master_university_id: str, task_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        report = await admin_actions.purge_university(engine, settings, redis, master_university_id)
        return report.model_dump()
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        # the route took both locks (cutover + scrape) under this task id
        # before enqueueing, same reasoning as cutover's own release above
        try:
            await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
            await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")
        finally:
            await redis.aclose()
            await engine.dispose()


@celery_app.task(name="purge_university", bind=True)
def purge_university(self: Any, master_university_id: str) -> dict[str, Any]:
    """Clean Up / Purge: hard-delete retired content, Pinecone-first.

    Moved off the request/response cycle (2026-10, real incident: Purge was
    the one admin action still awaited directly inside its route handler,
    unlike Scrape/Cutover's enqueue+poll -- for a university with a large
    backlog of flagged/superseded chunks (exactly what accumulates after
    repeated PDF scrapes), Pinecone's batched delete-then-confirm could run
    long enough to look like the whole site had hung, when only this one
    request was actually blocked)."""
    return asyncio.run(_run_purge_with_fresh_engine(master_university_id, self.request.id))


class EmbeddingMigrationHardTimeoutError(Exception):
    pass


def _embedding_migration_alarm_handler(signum: int, frame: Any) -> None:
    raise EmbeddingMigrationHardTimeoutError(
        f"embedding migration exceeded its {MIGRATION_HARD_DEADLINE_SECONDS}s hard "
        "wall-clock deadline -- something inside it was genuinely wedged, not just slow"
    )


# Real incident (2026-10): a zombied run occupied this project's single
# (--pool=solo) worker process for 2+ hours with no error and no further
# movement, blocking every single task enqueued after it (including 4
# more embedding-migration attempts the admin kept retrying) -- solo pool
# means exactly one task runs at a time, so a genuinely wedged task
# doesn't just fail slowly, it permanently starves the whole worker until
# something external kills the process. BATCH_DEADLINE_SECONDS
# (embedding_migration.py) already bounds any ONE batch, but can't help
# if the hang is somewhere OUTSIDE a batch (the initial SELECT, building
# the embedder pool, etc.) -- this is the outer backstop: a hard,
# OS-signal-delivered deadline around the ENTIRE task, Unix-only (SIGALRM
# doesn't exist on Windows, hence the hasattr guard -- never hit from a
# local Windows dev run anyway, only in the real Linux production
# container). Signals interrupt even a blocking syscall, which is
# stronger than asyncio.wait_for alone can guarantee for something stuck
# outside the event loop's own cooperative scheduling.
#
# Real follow-up (same incident, same day): even after this alarm fix,
# Cancel (POST /embedding-migration/cancel) "succeeded" (cleared the Redis
# lock, returned 200) but the next run ALSO got stuck immediately -- traced
# to Celery's own documented pool-support matrix: terminate=True is only
# honored under the prefork/eventlet pools, NEVER solo. The original
# wedged task kept running regardless of revoke, permanently occupying the
# only worker thread this process has, so every subsequent run just
# queued silently behind it. This is WHY run_embedding_migration_task is
# routed to its own "embedding_migration" queue (celery_app.task's queue=
# kwarg below), consumed by a SEPARATE worker process
# (celery-worker-migration in docker-compose.prod.yml) running
# --pool=prefork --concurrency=1 -- prefork has a real child process
# Celery CAN kill on revoke, unlike solo. The main celery-worker (scrape/
# cutover/purge/etc, still --pool=solo, see that service's own comment for
# why it must stay solo) is completely unaffected -- it never even sees
# embedding-migration tasks, since it only consumes the default queue.
MIGRATION_HARD_DEADLINE_SECONDS = 10800  # 3 hours -- raised from an
# original 45 min (2026-10, same day): the real production chunk total
# (~21,500) turned out to need far longer than first estimated, and 45
# min was cutting a genuinely still-working run off mid-flight, killing
# every batch in flight at that exact moment all at once (visible as a
# sudden burst of batch errors right around the 45-minute mark on 2 real
# runs) -- not a hang, just an artificially short ceiling for the real
# data volume. This is a pure backstop against a genuine hang (see this
# constant's own comment above), not a target duration -- raising it
# costs nothing when the run finishes faster, and this project's now-
# dedicated migration worker (celery-worker-migration) means a long run
# here still can't block scrape/cutover/purge/etc on the main worker.


async def _run_embedding_migration_with_fresh_engine(
    task: Any, requested_by_user_id: str, force: bool
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)

    def on_progress(stage: str, done: int, total: int, skipped: int) -> None:
        # Celery's own custom-state convention -- GET /tasks/{id}
        # (app/api/routes/tasks.py) surfaces this via TaskStatusResponse.
        # progress while the task is mid-run, so the admin UI can show a
        # real "university_chunks: 320/1558 (20,341 already migrated,
        # skipped)" bar instead of a bare spinner.
        task.update_state(
            state="PROGRESS",
            meta={"stage": stage, "done": done, "total": total, "skipped": skipped},
        )

    try:
        report = await embedding_migration.run_embedding_migration(
            engine, settings, on_progress=on_progress, force=force
        )
        # Real gap found live (2026-10): the Activity log only ever showed
        # an error COUNT ("671 batch error(s)"), never the real exception
        # text -- with no way to see WHY batches were failing, every fix
        # attempt was a guess. activity.log_action's own detail column is
        # capped at 500 chars (see its own docstring), so this includes
        # only the first error (most batch failures in one run share the
        # same root cause) rather than the whole list.
        sample_error = f" | first error: {report.errors[0]}" if report.errors else ""
        await activity.log_action(
            engine,
            requested_by_user_id,
            "embedding_migration_finished",
            detail=(
                f"chunks {report.university_chunks_migrated}/{report.university_chunks_total}"
                f" (+{report.university_chunks_skipped} skipped), "
                f"alumni {report.alumni_migrated}/{report.alumni_total}"
                f" (+{report.alumni_skipped} skipped), "
                f"approved {report.approved_corpus_migrated}/{report.approved_corpus_total}"
                f" (+{report.approved_corpus_skipped} skipped), "
                f"{len(report.errors)} batch error(s){sample_error}"
            ),
        )
        return report.model_dump()
    except Exception as exc:
        await activity.log_action(
            engine,
            requested_by_user_id,
            "embedding_migration_failed",
            detail=f"{type(exc).__name__}: {exc}"[:500],
        )
        raise
    finally:
        # the route's SET-NX guard (app/api/routes/embedding_migration.py)
        # self-expires on its own TTL, but clearing it here as soon as the
        # run actually finishes (success or failure) lets a real retry
        # start immediately instead of waiting out that TTL.
        await redis.delete("embedding_migration:running")
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="run_embedding_migration", bind=True, queue="embedding_migration")
def run_embedding_migration_task(
    self: Any, requested_by_user_id: str, force: bool = False
) -> dict[str, Any]:
    """One-off admin action (2026-10 Pinecone embedding-quota incident, see
    app/services/embedding_migration.py's own docstring): re-embeds every
    university chunk / alumni story / approved-corpus text via Gemini and
    upserts it back into the SAME Pinecone index/id. Not university-scoped,
    so it takes no scrape/cutover lock -- it only ever touches
    pinecone_status + Pinecone vectors, never any row a scrape/cutover/
    purge run would itself be mutating.

    force defaults to False: a plain re-run skips any row already confirmed
    on Gemini (embedding_model='gemini' AND pinecone_status='synced'), so
    a second run doesn't re-burn Gemini calls on rows the first run already
    finished. force=True is the explicit opt-in to redo everything anyway.

    Logs its OWN completion/failure to the Activity log (unlike every other
    task here, which relies on the enqueueing route's "started" log plus the
    admin watching the UI poll to completion) -- this one deliberately also
    survives the admin closing the tab or the frontend's poll ceiling (10
    min) being hit before a real ~1600-row run finishes, since without this
    there would be NO durable record that it ever actually completed.

    Wrapped in a hard SIGALRM deadline (MIGRATION_HARD_DEADLINE_SECONDS) --
    see that constant's own comment for the real incident this guards
    against: this --pool=solo worker can only run one task at a time, so a
    genuinely wedged run doesn't just fail, it permanently blocks every
    task enqueued after it."""
    has_alarm = hasattr(signal, "SIGALRM")
    if has_alarm:
        signal.signal(signal.SIGALRM, _embedding_migration_alarm_handler)
        signal.alarm(MIGRATION_HARD_DEADLINE_SECONDS)
    try:
        return asyncio.run(
            _run_embedding_migration_with_fresh_engine(self, requested_by_user_id, force)
        )
    finally:
        if has_alarm:
            signal.alarm(0)


async def _run_send_match_report_with_fresh_engine(submission_id: str) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        await report_delivery.send_match_report(engine, redis, settings, submission_id)
        return {"submission_id": submission_id, "sent": True}
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="send_match_report", bind=True)
def send_match_report(self: Any, submission_id: str) -> dict[str, Any]:
    """Renders the full-depth match report as a PDF, creates a download
    token, and emails the student a link (app.services.report_delivery).
    No distributed lock needed here (unlike scrape_university/
    cutover_university above) -- this task is short and a duplicate send
    on a rare retry is a harmless extra email, not a correctness risk the
    way a double scrape/cutover would be."""
    return asyncio.run(_run_send_match_report_with_fresh_engine(submission_id))


async def _run_alumni_zip_upload_with_fresh_engine(
    attempt_id: str,
    temp_zip_path: str,
    zip_filename: str,
    password: str | None = None,
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    try:
        try:
            zip_bytes = await asyncio.to_thread(Path(temp_zip_path).read_bytes)
        finally:
            # Always clear the temp file once it's been read (or an attempt
            # was made to) -- it holds real PII for as short a window as
            # possible, same reasoning as every other "raw content is never
            # persisted" rule in the alumni pipeline (app/services/
            # alumni_intake.py's own module docstring).
            await asyncio.to_thread(Path(temp_zip_path).unlink, missing_ok=True)
        result = await alumni_intake.bulk_upload_zip(
            engine, settings, zip_filename, zip_bytes, password=password, uploaded_by=uploaded_by
        )
        await upload_status.set_done(redis, attempt_id, result.batch_id)
        return result.model_dump()
    except Exception as exc:
        await upload_status.set_failed(redis, attempt_id, str(exc))
        raise
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="process_alumni_zip_upload", bind=True)
def process_alumni_zip_upload(
    self: Any,
    attempt_id: str,
    temp_zip_path: str,
    zip_filename: str,
    password: str | None = None,
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    """Real OCR/PII-redaction/LLM processing for one uploaded alumni ZIP,
    moved off the request/response cycle (2026-10, see bulk_upload_zip's
    own route docstring). No distributed lock -- unlike scrape/cutover,
    different alumni ZIPs have no cross-call conflict to guard against, and
    this preserves the exact same accepted at-least-once risk profile the
    old synchronous endpoint already had (app/services/upload_status.py's
    own docstring: a retried/duplicated call can still create a duplicate
    batch -- a known, deliberately deferred limitation, not made any worse
    by this move).

    password (2026-10) opens any password-protected PDF/DOCX among this
    zip's files -- travels through Celery's own Redis broker as a plain
    task argument for the few seconds until this task picks it up, same
    transient-exposure window the zip's own raw PII bytes already get via
    temp_zip_path above; never logged, never persisted anywhere past this
    one call.

    uploaded_by (2026-10) is the enqueuing route's own admin_users.user_id
    -- the worker process has no HTTP request to read it from, so it
    travels through Celery the same way password does."""
    return asyncio.run(
        _run_alumni_zip_upload_with_fresh_engine(
            attempt_id, temp_zip_path, zip_filename, password, uploaded_by
        )
    )
