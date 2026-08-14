"""One-off import: bootstrap universities from the Data team's HSEDU Excel
rollup (docs/roadmap.md, Sprint 9). See app/services/excel_import.py for the
real per-row design (two real LLM calls -- identity validation, then
requirements extraction) and why a flagged row is skipped, never auto-fixed
or auto-dropped.

Structurally a sibling to app/services/scraping.py::run_scrape: each row
goes through create_university -> insert_staging_chunks ->
upsert_chunk_embeddings -> run_cutover, so imported content is live
(matching-eligible), not left sitting in 'staging' forever.

Idempotent / resumable across a daily quota ceiling: the free-tier Gemini
key's real fixed daily request limit (500 RPD) is LOWER than a full run's
real cost -- 275 rows x 2 (validate+extract) = 550 is only the validate/
extract floor; each successfully-imported row ALSO makes one real
classify_chunk_programs_or_empty call per chunk its narrative splits into
(Sprint 8 Part B tagging, inside insert_staging_chunks), which real-
measured at ~2.7 chunks/university across this import. The real,
first-attempt-success floor for a full run is therefore closer to
~978 calls (202 imports x ~4.7 + 27 incoherent x 1, from the actual Sprint 9
run) -- before counting RetryingStructuredLLM's up to 4x retry multiplier on
anything that hits a transient rate limit. A single run can legitimately
span more than one calendar day. Every run reads --report (if it already exists)
first, skips any source_slug already in a SETTLED outcome (imported,
skipped_incoherent, skipped_no_content, skipped_missing_country -- a real,
completed attempt), and only processes the rest. skipped_rate_limited rows
are deliberately NOT
settled, so a future run naturally retries them without re-billing or
re-processing anything that already succeeded. The report file accumulates
across runs (merged, not overwritten).

Usage:
    python scripts/import_excel_universities.py <path-to-xlsx> [--limit N] [--report PATH]

--limit caps how many NEW (not-yet-settled) rows this run processes -- omit
for all remaining rows.
--report defaults to import_report.json in the current directory: every
row's outcome is recorded there, keyed by source_slug -- master_university_id
is auto-generated, not slug-derived (real source_slugs run up to 53 chars,
too long to safely embed in the 50-char master_university_id column), so
this report is the only durable source_slug -> master_university_id mapping.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.excel_import import SETTLED_OUTCOMES, ImportRowResult, import_one_row
from app.services.llm import get_structured_llm
from app.services.xlsx_reader import parse_excel_rows

# Bounded for the same free-tier-Gemini-key reasoning as
# scraping.py::CHUNK_TAGGING_CONCURRENCY / backfill_chunk_program_tags.py --
# each row makes 2 real LLM calls (validate + extract), plus a real cutover.
CONCURRENCY = 5


def load_prior_results(path: str) -> list[dict]:
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8") as report_file:
        return json.load(report_file)


def write_report(results: list[ImportRowResult], path: str) -> None:
    with open(path, "w", encoding="utf-8") as report_file:
        json.dump([r.model_dump() for r in results], report_file, indent=2)


async def run_import(
    xlsx_path: str, limit: int | None, report_path: str
) -> tuple[list[ImportRowResult], int]:
    """Returns (merged_results, unexpected_error_count). merged_results is
    every prior SETTLED row plus this run's freshly processed rows -- the
    complete current state across however many runs this has taken.

    Writes report_path INCREMENTALLY, after every single row completes (not
    once at the very end) -- the same class of bug this session's
    upload_status.py already exists to prevent for a different pipeline: a
    single write-at-the-end loses every real result if the process stalls or
    is killed partway through. A stalled/killed run here now loses at most
    the one row in flight when it stops, never the whole batch.
    """
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis: Redis = Redis.from_url(settings.redis_url)
    llm = get_structured_llm(settings)

    prior = load_prior_results(report_path)
    prior_settled = [
        ImportRowResult(**entry) for entry in prior if entry["outcome"] in SETTLED_OUTCOMES
    ]
    settled_slugs = {result.source_slug for result in prior_settled}

    all_rows = parse_excel_rows(xlsx_path)
    rows_to_process = [row for row in all_rows if row.get("source_slug") not in settled_slugs]
    if limit is not None:
        rows_to_process = rows_to_process[:limit]

    # source_slug -> ImportRowResult, seeded with prior settled rows; updated
    # (and persisted) after every row this run completes, success or graceful
    # skip alike -- write_lock keeps concurrent completions from corrupting
    # the file with interleaved writes.
    accumulated: dict[str, ImportRowResult] = {r.source_slug: r for r in prior_settled}
    write_lock = asyncio.Lock()
    unexpected_errors = 0

    async def _persist_current_state() -> None:
        async with write_lock:
            write_report(list(accumulated.values()), report_path)

    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def _one(row: dict[str, str | None]) -> None:
        nonlocal unexpected_errors
        async with semaphore:
            try:
                result = await import_one_row(engine, settings, redis, llm, row)
            except BaseException as exc:
                # LLMRateLimitError is already caught inside import_one_row --
                # anything reaching here is a genuinely unexpected failure (a
                # real bug, a DB/Pinecone blip). Never silently drop it, but
                # also never let it kill the rest of the batch: log it loudly
                # and leave this row unsettled so the next run retries it.
                unexpected_errors += 1
                print(
                    f"UNEXPECTED ERROR for {row.get('source_slug')!r}: {exc!r} "
                    "-- left unsettled, will retry on next run",
                    flush=True,
                )
                return
        accumulated[result.source_slug] = result
        await _persist_current_state()

    await asyncio.gather(*(_one(row) for row in rows_to_process), return_exceptions=True)

    await redis.aclose()
    await engine.dispose()
    return list(accumulated.values()), unexpected_errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx_path")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--report", type=str, default="import_report.json")
    args = parser.parse_args()

    start = time.perf_counter()
    results, unexpected_errors = asyncio.run(run_import(args.xlsx_path, args.limit, args.report))
    elapsed_seconds = time.perf_counter() - start

    write_report(results, args.report)

    print(
        {
            "total_rows_in_report": len(results),
            "imported": sum(1 for r in results if r.outcome == "imported"),
            "skipped_incoherent": sum(1 for r in results if r.outcome == "skipped_incoherent"),
            "skipped_no_content": sum(1 for r in results if r.outcome == "skipped_no_content"),
            "skipped_rate_limited": sum(1 for r in results if r.outcome == "skipped_rate_limited"),
            "skipped_missing_country": sum(
                1 for r in results if r.outcome == "skipped_missing_country"
            ),
            "unexpected_errors_this_run": unexpected_errors,
            "elapsed_seconds": elapsed_seconds,
            "report_path": args.report,
        }
    )
