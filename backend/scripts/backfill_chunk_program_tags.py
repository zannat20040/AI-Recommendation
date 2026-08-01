"""One-off backfill: Sprint 8 Part B's detected_program_tags for chunks that
predate the tagging pipeline (docs/roadmap.md). Future chunks are tagged at
insert time (app/services/scraping.py::insert_staging_chunks) -- this script
only covers rows that already existed before that change landed.

Operates entirely against university_chunks.raw_chunked_data, already
persisted in Postgres regardless of status (staging/scraped/flagged) or
Pinecone sync state -- no re-scrape needed. For each untagged, non-superseded
row: classify, UPDATE the Postgres column, and -- only when a live vector
actually exists (pinecone_status = 'synced') -- push the same tags into that
vector's Pinecone metadata via a metadata-only index.update (mirrors
cutover.py's _set_pinecone_status_sync; no re-embedding). Rows with
pinecone_status = 'orphaned' get the Postgres column populated only; the
existing purge-retry/consistency-scan path reconciles orphaned vectors
separately, untouched by this script.

Safe to re-run in the default (IS NULL) mode: an interrupted run picks up
where it left off, since NULL unambiguously means "never touched."

--target-empty switches to a SEPARATE use case (docs/roadmap.md §9.12): some
chunks were already run through classify_chunk_programs_or_empty once and
landed on a real, persisted `[]` -- either genuinely (no matching programs)
or because that one call was silently rate-limited (the classifier fails
open to `[]`, indistinguishable from a real empty result). `[]` is therefore
NOT a safe "never touched" marker the way NULL is: re-selecting by
`detected_program_tags = '{}'` alone would re-process a chunk forever, even
after a legitimate empty re-classification. --report PATH closes that gap:
every chunk_id this run (or a prior run pointed at the same report file)
has already written a result for -- whatever the resulting tags were -- is
loaded at start and excluded from selection, and the report is rewritten
after every single chunk completes (not once at the end), so a killed run
loses at most the one chunk in flight.

--target-empty is ALSO scoped to source_type = 'excel' (real, confirmed bug,
fixed 2026-08-02 -- docs/roadmap.md §9.12's addendum): an earlier version of
this query had no data_source/source_type filter at all, selected
system-wide by `detected_program_tags = '{}'` ordered by chunk_id ASC, and a
real `--limit 250` run burned ~912s of Gemini calls re-classifying the
original 5 scraped universities' already-correctly-tagged chunks (the
lowest chunk_ids) instead of the intended Excel-imported population.
Filtering directly on university_chunks.source_type (already a real column
on this table, no join needed) is the real target: Sprint 9's Excel import
always writes source_type='excel' for its own chunks
(app/services/excel_import.py), and no non-excel chunk should ever be a
--target-empty candidate.

Usage:
    python scripts/backfill_chunk_program_tags.py [--limit N]
    python scripts/backfill_chunk_program_tags.py --target-empty --limit N --report PATH

--limit caps how many chunks this run processes (for a real small-batch
timing measurement before committing to the full backfill) -- omit for a
full run.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from pinecone import Pinecone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.chunk_tagging import classify_chunk_programs_or_empty
from app.services.llm import get_structured_llm

# matches app/services/scraping.py::CHUNK_TAGGING_CONCURRENCY -- same
# free-tier-Gemini-key rate-limit reasoning applies here
CONCURRENCY = 5

_SELECT_UNTAGGED_CHUNKS = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags IS NULL
    ORDER BY chunk_id
    LIMIT :limit
    """)

_SELECT_UNTAGGED_CHUNKS_FOR_UNIVERSITY = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags IS NULL
      AND master_university_id = :master_university_id
    ORDER BY chunk_id
    LIMIT :limit
    """)

# --target-empty counterparts of the two queries above -- same shape, real
# empty-array condition instead of NULL. See the module docstring for why
# this needs --report to be actually resumable, unlike the NULL-mode pair.
# source_type = 'excel' scoping is the 2026-08-02 fix for the real scoping
# bug docs/roadmap.md §9.12's addendum describes -- without it, this
# selected system-wide (any source_type) ordered by chunk_id ASC, so the
# original scraped universities' already-correctly-tagged low chunk_ids were
# always picked first, never the intended Excel-imported population.
_SELECT_EMPTY_TAGGED_CHUNKS = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags = '{}'
      AND source_type = 'excel'
    ORDER BY chunk_id
    LIMIT :limit
    """)

_SELECT_EMPTY_TAGGED_CHUNKS_FOR_UNIVERSITY = text("""
    SELECT chunk_id, raw_chunked_data, pinecone_status
    FROM university_chunks
    WHERE superseded_at IS NULL AND detected_program_tags = '{}'
      AND source_type = 'excel'
      AND master_university_id = :master_university_id
    ORDER BY chunk_id
    LIMIT :limit
    """)

_UPDATE_CHUNK_TAGS = text("""
    UPDATE university_chunks SET detected_program_tags = :tags WHERE chunk_id = :chunk_id
    """)


def _update_pinecone_metadata_sync(settings, chunk_id: int, tags: list[str]) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    index.update(id=str(chunk_id), set_metadata={"detected_program_tags": tags})


async def _tag_one(
    engine, settings, llm, semaphore, chunk_id, raw_text, pinecone_status
) -> list[str]:
    async with semaphore:
        tags = await classify_chunk_programs_or_empty(llm, raw_text)
    async with engine.begin() as conn:
        await conn.execute(_UPDATE_CHUNK_TAGS, {"chunk_id": chunk_id, "tags": tags})
    if pinecone_status == "synced":
        await asyncio.to_thread(_update_pinecone_metadata_sync, settings, chunk_id, tags)
    return tags


def load_prior_report_entries(path: str | None) -> list[dict]:
    if not path or not Path(path).exists():
        return []
    with open(path, encoding="utf-8") as report_file:
        return json.load(report_file)


def write_report(entries: list[dict], path: str) -> None:
    with open(path, "w", encoding="utf-8") as report_file:
        json.dump(entries, report_file, indent=2)


async def run_backfill(
    limit: int | None,
    master_university_id: str | None = None,
    target_empty: bool = False,
    report_path: str | None = None,
) -> dict:
    """master_university_id scopes the run to one university -- normally
    unset (a full backfill), but also useful for a targeted re-run (e.g. a
    single university's rows failed and need retrying) without re-touching
    everything else already tagged.

    target_empty/report_path are the --target-empty use case (see module
    docstring): report_path, when given, is loaded first and any chunk_id
    already present in it -- regardless of what tags it landed on -- is
    excluded from selection, then rewritten after every chunk this run
    completes.
    """
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    llm = get_structured_llm(settings)

    prior_entries = load_prior_report_entries(report_path)
    already_processed = {entry["chunk_id"] for entry in prior_entries}

    async with engine.connect() as conn:
        if master_university_id is not None:
            query = (
                _SELECT_EMPTY_TAGGED_CHUNKS_FOR_UNIVERSITY
                if target_empty
                else _SELECT_UNTAGGED_CHUNKS_FOR_UNIVERSITY
            )
            rows = (
                await conn.execute(
                    query,
                    {"limit": limit or 1_000_000, "master_university_id": master_university_id},
                )
            ).all()
        else:
            query = _SELECT_EMPTY_TAGGED_CHUNKS if target_empty else _SELECT_UNTAGGED_CHUNKS
            rows = (await conn.execute(query, {"limit": limit or 1_000_000})).all()

    rows = [row for row in rows if row.chunk_id not in already_processed]

    accumulated: dict[int, list[str]] = {
        entry["chunk_id"]: entry["tags"] for entry in prior_entries
    }
    write_lock = asyncio.Lock()

    async def _persist_current_state() -> None:
        if report_path is None:
            return
        async with write_lock:
            write_report(
                [{"chunk_id": cid, "tags": tags} for cid, tags in accumulated.items()],
                report_path,
            )

    semaphore = asyncio.Semaphore(CONCURRENCY)
    start = time.perf_counter()

    async def _one(row) -> None:
        tags = await _tag_one(
            engine,
            settings,
            llm,
            semaphore,
            row.chunk_id,
            row.raw_chunked_data,
            row.pinecone_status,
        )
        accumulated[row.chunk_id] = tags
        await _persist_current_state()

    await asyncio.gather(*(_one(row) for row in rows))
    elapsed_seconds = time.perf_counter() - start
    await engine.dispose()
    return {"chunks_tagged": len(rows), "elapsed_seconds": elapsed_seconds}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--university-id", type=str, default=None)
    parser.add_argument("--target-empty", action="store_true")
    parser.add_argument("--report", type=str, default=None)
    args = parser.parse_args()
    result = asyncio.run(
        run_backfill(
            args.limit,
            master_university_id=args.university_id,
            target_empty=args.target_empty,
            report_path=args.report,
        )
    )
    print(result)
