"""Autonomous pipeline agent: an on-demand, admin-triggered run of the
whole CRM-to-live-data pipeline (CRM Sync -> University Mapping -> Missing
Data Search -> Course Scraping -> Data Review -> Make Live -> Clean Up Old
Data) for one or more selected universities, with ZERO human checkpoint
anywhere in the run -- including the two highest-risk steps (AI-sourced
missing-field autofill with no review, and Publish/cutover with no
review). This is an explicit, informed product decision (2026-10), not an
oversight -- see the plan this was built from for the full discussion.
Because there's no in-run checkpoint, every decision this module makes is
written to the pipeline_agent_* audit tables (app.services.
pipeline_agent_log) as it goes, so an admin can review exactly what
happened after the fact.

Architecture: ONE Celery task (app.worker.run_pipeline_agent_task) that
directly awaits each stage's existing service function in sequence --
matching this codebase's only existing pattern for long-running work
(scrape_university/cutover_university's own _run_..._with_fresh_engine
wrappers), not a chain/chord of sibling tasks.

CRM Sync + University Mapping run ONCE per agent run, across the WHOLE
CRM catalog, not scoped to the target universities -- crm_client.
fetch_crm_courses has no per-university filter, and course_entry_import.
commit_session's own per-row logic can't be scoped down without
reimplementing it. This is safe and reuses the exact same, already-
idempotent commit_session the manual "Sync from CRM" admin flow uses.
Only the later stages (missing-field research, scrape, cutover, cleanup)
are scoped to the admin's selected target universities.

Mapping fallback: a CRM (university, campus) group with no mapping yet is
auto-mapped only on a HIGH-CONFIDENCE fuzzy match (university_fuzzy_
match.is_high_confidence); anything else is left unmapped (skipped, never
guess-merged) -- same as it would be for a human to map manually later.
The existing manual admin-driven import UI and its "never automatic/
fuzzy" design are untouched; this is a scoped override for this
autonomous flow alone.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import (
    course_entries,
    course_entry_import,
    course_field_research,
    course_import_lock,
    course_pdf,
    cutover,
    pdf_sources,
    pipeline_agent_log,
    scrape_lock,
    scraping,
    university_fuzzy_match,
)
from app.services.course_entry_import import MappingEntry
from app.services.llm import get_structured_llm

logger = logging.getLogger(__name__)

# 2-3 consecutive misses before auto-delete, per explicit product decision
# (2026-10) -- picked the conservative end of that range (3) to protect
# against a transient/partial CRM sync wrongly deleting real data, since
# there's no human in this flow to catch that mistake.
AUTO_CLEANUP_MISS_THRESHOLD = 3


class PipelineAgentCrmBusyError(Exception):
    def __init__(self) -> None:
        super().__init__("a CRM import commit is already in flight -- try again shortly")


async def _sync_and_resolve_mapping(
    engine: AsyncEngine, redis: Redis, settings: Settings, run_id: str
) -> None:
    """Stage 1+2, run once for the whole run (see module docstring for why
    this can't be scoped to just the target universities)."""
    async with httpx.AsyncClient() as client:
        session = await course_entry_import.create_session_from_crm(redis, client, settings)
    await pipeline_agent_log.write_stage_log(
        engine,
        run_id,
        "crm_sync",
        "ok",
        detail={"total_rows": session.total_rows, "groups": len(session.groups)},
    )

    mapping = await course_entry_import.get_mapping(engine)
    candidates = [
        (u["master_university_id"], u["university_name"])
        for u in await course_entries.list_universities_for_picker(engine)
    ]
    updates: dict[str, MappingEntry] = {}
    for group in session.groups:
        existing = mapping.get(group.key)
        if existing is not None and (existing.master_university_id or existing.skipped):
            continue  # already resolved (by a human, or a prior agent run) -- never touched again
        best_id, best_name, score = university_fuzzy_match.best_fuzzy_match(
            group.university, candidates
        )
        if best_id is not None and university_fuzzy_match.is_high_confidence(score):
            updates[group.key] = MappingEntry(
                master_university_id=best_id, university_name=best_name
            )
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "mapping",
                "ok",
                master_university_id=best_id,
                detail={"crm_university": group.university, "campus": group.campus, "score": score},
            )
        else:
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "mapping",
                "skipped",
                detail={
                    "crm_university": group.university,
                    "campus": group.campus,
                    "best_score": score,
                },
            )
    if updates:
        await course_entry_import.update_mapping(engine, updates, settings, redis)

    # course_import_lock is keyed by whatever id is passed to acquire/release
    # -- commit_session releases it using session.session_id in its own
    # finally block, so it must be acquired with that exact same id here
    # (same contract app/api/routes/course_entry_import.py's commit route
    # already follows).
    if not await course_import_lock.acquire(redis, session.session_id):
        await pipeline_agent_log.write_stage_log(
            engine,
            run_id,
            "crm_sync",
            "error",
            detail={"reason": "a CRM import commit is already in flight"},
        )
        raise PipelineAgentCrmBusyError()
    await course_entry_import.commit_session(engine, redis, session.session_id)


async def _push_entry_to_scrape(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_id: str, entry_id: int
) -> str | None:
    """Service-level equivalent of app/api/routes/course_entries.py's
    push_course_to_scrape ROUTE handler -- that logic lives on the route
    itself (not a reusable service function), so this replicates its exact
    sequence rather than calling the route over HTTP from inside a Celery
    task. Returns the new pdf_source_id."""
    entry = await course_entries.get_course_entry(engine, master_university_id, entry_id)
    university_name = await course_entries.get_university_name(engine, master_university_id)
    if entry.pushed_pdf_source_id is not None:
        try:
            await pdf_sources.flag_pdf_removed(
                engine, settings, redis, master_university_id, entry.pushed_pdf_source_id
            )
        except pdf_sources.PdfNotFoundError:
            pass
    pdf_bytes = course_pdf.render_course_pdf(entry, university_name)
    filename = course_pdf.build_course_pdf_filename(entry)
    new_source = await pdf_sources.save_pdf(
        engine, settings, master_university_id, filename, pdf_bytes
    )
    await course_entries.mark_course_downloaded(engine, master_university_id, entry_id)
    await course_entries.set_pushed_pdf_source(
        engine, master_university_id, entry_id, new_source.pdf_id
    )
    return new_source.pdf_id


async def _run_one_university(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    task_id: str,
    run_id: str,
    master_university_id: str,
    task_is_alive: Callable[[str], Awaitable[bool]],
) -> dict:
    """Stages 3-7 for one target university, holding its scrape+cutover
    locks for the whole duration (stops a human from manually scraping/
    cutting-over mid-run, not just during the scrape/cutover stages)."""
    acquired_cutover, _ = await scrape_lock.acquire_with_stale_takeover(
        redis, master_university_id, task_id, "cutover", task_is_alive
    )
    if not acquired_cutover:
        await pipeline_agent_log.write_stage_log(
            engine,
            run_id,
            "lock",
            "skipped",
            master_university_id,
            detail={"reason": "cutover lock held"},
        )
        return {"skipped": "locked"}
    acquired_scrape, _ = await scrape_lock.acquire_with_stale_takeover(
        redis, master_university_id, task_id, "scrape", task_is_alive
    )
    if not acquired_scrape:
        await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
        await pipeline_agent_log.write_stage_log(
            engine,
            run_id,
            "lock",
            "skipped",
            master_university_id,
            detail={"reason": "scrape lock held"},
        )
        return {"skipped": "locked"}

    renew_task = asyncio.create_task(
        scrape_lock.renew_locks_periodically(
            redis, master_university_id, task_id, ("cutover", "scrape")
        )
    )
    try:
        touched = 0

        # Stage 3: missing-data research over every current course entry.
        domain = await course_field_research.official_domain(engine, master_university_id)
        if domain is None:
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "research",
                "skipped",
                master_university_id,
                detail={
                    "reason": "no official website on file (set it on the university's "
                    "Requirements card, or add an active whitelist URL)"
                },
            )
        else:
            llm = get_structured_llm(settings)
            for entry in await course_entries.list_course_entries(engine, master_university_id):
                researched = await course_field_research.research_missing_fields_for_course(
                    settings, llm, entry, domain
                )
                for rf in researched:
                    await pipeline_agent_log.write_field_research_log(
                        engine,
                        run_id,
                        master_university_id,
                        entry.id,
                        rf.field_path,
                        rf.outcome,
                        value=rf.value,
                        source_url=rf.source_url,
                        evidence=rf.evidence,
                        confidence=rf.confidence,
                    )
                applied = await course_field_research.apply_researched_fields(
                    engine, master_university_id, entry.id, researched
                )
                if applied is not None:
                    touched += 1

        # Stage 4: push every entry edited since it was last pushed --
        # DB-driven selection (not "touched this run"), see
        # course_entries.list_entries_needing_scrape_push's own docstring
        # for why this is what makes a post-crash re-run cheap.
        to_push = await course_entries.list_entries_needing_scrape_push(
            engine, master_university_id
        )
        pdf_ids = []
        for entry in to_push:
            pdf_id = await _push_entry_to_scrape(
                engine, settings, redis, master_university_id, entry.id
            )
            if pdf_id is not None:
                pdf_ids.append(pdf_id)

        scrape_report = None
        if not pdf_ids:
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "scrape",
                "skipped",
                master_university_id,
                detail={"reason": "nothing needed (re-)scraping this run"},
            )
        else:
            scrape_report = await scraping.run_scrape(
                engine, settings, master_university_id, url_ids=None, pdf_ids=pdf_ids
            )
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "scrape",
                "ok",
                master_university_id,
                detail=scrape_report.model_dump(),
            )

        # Stage 5: sanity check -- same fields the admin UI's own
        # formatScrapeResult already uses to decide "was this clean".
        is_clean = bool(
            scrape_report is not None
            and scrape_report.pages_failed == 0
            and scrape_report.delta_check_error is None
            and scrape_report.pinecone_upserted
        )

        # Stage 6: cutover, only if clean.
        cutover_applied = False
        if is_clean:
            cutover_report = await cutover.run_cutover(
                engine, settings, redis, master_university_id
            )
            cutover_applied = cutover_report.success
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "cutover",
                "ok" if cutover_report.success else "error",
                master_university_id,
                detail=cutover_report.model_dump(),
            )
        elif scrape_report is not None:
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "cutover",
                "skipped",
                master_university_id,
                detail={"reason": "scrape result was not clean"},
            )

        # Stage 7: cleanup -- hard-delete only courses missed 3+ consecutive syncs.
        eligible = [
            e
            for e in await course_entries.list_pending_removal(engine, master_university_id)
            if e.consecutive_missed_syncs >= AUTO_CLEANUP_MISS_THRESHOLD
        ]
        for entry in eligible:
            pdf_source_id = await course_entries.delete_course_entry(
                engine, master_university_id, entry.id
            )
            if pdf_source_id is not None:
                try:
                    await pdf_sources.flag_pdf_removed(
                        engine, settings, redis, master_university_id, pdf_source_id
                    )
                except pdf_sources.PdfNotFoundError:
                    pass
            await pipeline_agent_log.write_stage_log(
                engine,
                run_id,
                "cleanup",
                "ok",
                master_university_id,
                detail={
                    "course_entry_id": entry.id,
                    "course_name": entry.course_name,
                    "consecutive_missed_syncs": entry.consecutive_missed_syncs,
                },
            )

        return {
            "touched": touched,
            "pushed_to_scrape": len(pdf_ids),
            "cutover_applied": cutover_applied,
            "cleaned_up": len(eligible),
        }
    finally:
        renew_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await renew_task
        await scrape_lock.release(redis, master_university_id, task_id, kind="cutover")
        await scrape_lock.release(redis, master_university_id, task_id, kind="scrape")


async def run_pipeline_agent(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    task_id: str,
    run_id: str,
    target_university_ids: list[str],
    requested_by_user_id: str,
    task_is_alive: Callable[[str], Awaitable[bool]],
) -> pipeline_agent_log.RunDetail:
    """Entry point, called by app.worker.run_pipeline_agent_task. One
    university's failure is caught and logged without aborting the rest
    of the run -- a real CRM-sync/mapping failure at the top IS fatal to
    the whole run (nothing downstream has valid, current data to work
    from otherwise)."""
    await pipeline_agent_log.create_run(
        engine, run_id, task_id, requested_by_user_id, target_university_ids
    )
    try:
        await _sync_and_resolve_mapping(engine, redis, settings, run_id)
        for master_university_id in target_university_ids:
            await pipeline_agent_log.start_university_run(engine, run_id, master_university_id)
            try:
                summary = await _run_one_university(
                    engine, settings, redis, task_id, run_id, master_university_id, task_is_alive
                )
                status = "skipped_locked" if summary.get("skipped") == "locked" else "done"
                await pipeline_agent_log.finish_university_run(
                    engine, run_id, master_university_id, status, summary=summary
                )
            except (
                Exception
            ) as exc:  # noqa: BLE001 -- one university's crash must never abort the rest
                logger.exception(
                    "pipeline agent run %r failed for university %r", run_id, master_university_id
                )
                await pipeline_agent_log.finish_university_run(
                    engine, run_id, master_university_id, "failed", error=repr(exc)
                )
        await pipeline_agent_log.finalize_run(engine, run_id, "done")
    except Exception as exc:
        logger.exception("pipeline agent run %r failed", run_id)
        await pipeline_agent_log.finalize_run(engine, run_id, "failed", error=repr(exc))
        raise
    return await pipeline_agent_log.get_run_detail(engine, run_id)
