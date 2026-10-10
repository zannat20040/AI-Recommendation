"""One-time admin action: re-embed every already-stored university chunk /
alumni story / approved-corpus text via Gemini (app/services/gemini_embed.py)
and upsert it back into the SAME Pinecone index, at the SAME vector id --
replacing every vector built with Pinecone's hosted multilingual-e5-large
inference (2026-10 incident: that model's org-wide monthly token quota is
exhausted -- see roadmap §9.51 and gemini_embed.py's own docstring).

By default (force=False), processes every row that SHOULD have a live
vector and ISN'T already confirmed on Gemini -- never just rows currently
marked pinecone_status='orphaned'. Real gap confirmed this session:
alumni_profiles had 30+ rows but the alumni Pinecone index held only 8
vectors -- fully explained by _MARK_ALUMNI_ORPHANED already firing
correctly on embed failure (app/services/alumni.py's map_outcome), but
retry_sync.py's own per-row "Retry sync" action only ever fixes an
'orphaned' row ONE AT A TIME on request, and the SAME quota problem was
blocking every retry attempt too -- the backlog just grew, unresolved,
admin action by admin action. The FIRST real run after this migration
existed needs to cover every ALREADY-synced-but-still-e5 vector too, not
just orphaned ones: a Pinecone index mixing e5 and Gemini vectors would
silently produce meaningless cross-model similarity scores for any query
embedded with the other model (see matching_retrieval.py's own docstring
on why query/document embeddings must share one semantic space). The
embedding_model column (migration ce1643bda2e4) is what lets a SECOND run
tell "already fixed" apart from "still needs fixing," so it doesn't repeat
that same expensive work for nothing -- see run_embedding_migration's own
`force` parameter for the explicit opt-out of this skip.

alumni_profiles/approved_recommendations are small tables where every row
genuinely does need a live vector, so those two really are unconditional.
university_chunks is NOT: flagged content and superseded-staging rows
(both retired, awaiting Purge) never need a live vector at all -- see
_SELECT_CHUNKS_INCREMENTAL/_SELECT_CHUNKS_FORCE's own comment below. (A
real production chunk count was first compared against a Pinecone vector
count read from the DEV Pinecone account -- a separate project from prod,
last synced 2026-08-01 -- which wrongly looked like a huge gap; the real
production total is legitimately in the tens of thousands across every
scraped university, not a bug. The flagged/superseded filter below is
still correct and worth keeping, just smaller in practice than first
estimated.)

University-chunk metadata is rebuilt from each row's REAL current status
column -- deliberately NOT reusing scraping.py's _vector_metadata (which
hardcodes status="staging", correct only at initial-scrape-upsert time when
a chunk is always newly staged; most chunks reaching this migration are
already live/'scraped', and hardcoding "staging" here would wrongly tell
Pinecone every live chunk is still staging).

Approved-corpus text is rebuilt via the exact same join
sync_approved_recommendation (approved_corpus.py) used at write time
(student_submissions, for the desired_degree_level/desired_course/
preferred_countries fields approved_recommendations itself never stores) --
not the row's own english_test_type/score copy, so the rebuilt text matches
what was originally embedded, not a close-but-different reconstruction.
"""

import asyncio
import logging
from collections.abc import Callable
from types import SimpleNamespace

from pinecone import Pinecone
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.alumni_story import _upsert_story_vector_sync
from app.services.approved_corpus import _build_embeddable_text, _upsert_corpus_vector_sync
from app.services.gemini_embed import EMBED_TASK_DOCUMENT, Embedder, get_embedder

logger = logging.getLogger(__name__)

MIGRATION_EMBED_BATCH_SIZE = 32

# Real incident (2026-10): a live production run showed progress stuck at
# the same batch for a long time with no error and no further movement.
# GeminiEmbedder/RetryingEmbedder (gemini_embed.py) already bound the
# embed call itself, but the per-batch Pinecone upsert call
# (_upsert_chunk_vectors_sync et al) has no timeout anywhere -- a hung
# network call there would block this whole migration forever with
# nothing to catch it. Wrapping each batch's full body (embed + upsert +
# mark-synced) in asyncio.wait_for guarantees every batch either finishes
# or raises TimeoutError within this bound, which the existing per-batch
# try/except already treats as a normal, recorded failure -- the loop
# always keeps moving to the next batch instead of stalling indefinitely.
BATCH_DEADLINE_SECONDS = 120.0

# Called after every batch (success or failure) with the stage name and
# cumulative progress -- lets a caller (worker.py's Celery task) surface
# real, live progress via Celery's own update_state, instead of the
# all-or-nothing single report this function used to return. Optional and
# purely observational: it never affects what gets migrated or how errors
# are handled.
ProgressCallback = Callable[[str, int, int], None]


def _noop_progress(stage: str, done: int, total: int) -> None:
    pass


class EmbeddingMigrationReport(BaseModel):
    university_chunks_total: int
    university_chunks_migrated: int
    alumni_total: int
    alumni_migrated: int
    approved_corpus_total: int
    approved_corpus_migrated: int
    errors: list[str]


# university_chunks, unlike alumni_profiles/approved_recommendations, was
# originally queried unconditionally too (see this module's own docstring
# correction above) -- wrong here: flagged chunks (CLAUDE.md: "remove" =
# flag, never deleted, and Restore never resurrects old chunks -- see this
# project's own Restore design decision) and staging chunks already
# superseded by a later scrape (awaiting Purge) are retired content that
# was NEVER meant to have a live vector in the first place. Same
# eligibility retry_sync.py's retry_chunk_sync already uses, for the exact
# same reason stated in its own docstring: flagged/superseded rows
# "already have a working remedy (Purge, since they're retired content
# either way)" -- re-embedding them would burn real Gemini calls on
# content intentionally excluded from search.
#
# Two variants per content type: the default (incremental) one additionally
# skips any row already confirmed on Gemini (embedding_model='gemini' AND
# pinecone_status='synced' -- an 'orphaned' row is always re-attempted
# regardless of embedding_model, since 'orphaned' means no working vector
# exists at all right now). `force=True` (run_embedding_migration's own
# parameter) uses the _FORCE variant instead, which drops that skip and
# reprocesses everything eligible -- a deliberate, explicit opt-in for "I
# know some of this already succeeded, redo it anyway," not the default.
_SELECT_CHUNKS_INCREMENTAL = text("""
    SELECT chunk_id, master_university_id, source_type, source_url, pdf_id,
           data_type, raw_chunked_data, status,
           COALESCE(detected_program_tags, '{}') AS detected_program_tags
    FROM university_chunks
    WHERE (status = 'scraped' OR (status = 'staging' AND superseded_at IS NULL))
      AND NOT (embedding_model = 'gemini' AND pinecone_status = 'synced')
    ORDER BY chunk_id
    """)

_SELECT_CHUNKS_FORCE = text("""
    SELECT chunk_id, master_university_id, source_type, source_url, pdf_id,
           data_type, raw_chunked_data, status,
           COALESCE(detected_program_tags, '{}') AS detected_program_tags
    FROM university_chunks
    WHERE status = 'scraped' OR (status = 'staging' AND superseded_at IS NULL)
    ORDER BY chunk_id
    """)

_MARK_CHUNK_SYNCED = text(
    "UPDATE university_chunks SET pinecone_status = 'synced', embedding_model = 'gemini' "
    "WHERE chunk_id = :chunk_id"
)

_SELECT_ALUMNI_INCREMENTAL = text("""
    SELECT alumni_id, raw_success_story_text FROM alumni_profiles
    WHERE raw_success_story_text IS NOT NULL
      AND NOT (embedding_model = 'gemini' AND pinecone_status = 'synced')
    ORDER BY alumni_id
    """)

_SELECT_ALUMNI_FORCE = text("""
    SELECT alumni_id, raw_success_story_text FROM alumni_profiles
    WHERE raw_success_story_text IS NOT NULL
    ORDER BY alumni_id
    """)

_MARK_ALUMNI_SYNCED = text(
    "UPDATE alumni_profiles SET pinecone_status = 'synced', embedding_model = 'gemini' "
    "WHERE alumni_id = :alumni_id"
)

# Same join sync_approved_recommendation (approved_corpus.py) uses at write
# time -- approved_recommendations itself never stores desired_degree_level/
# desired_course/preferred_countries, only student_submissions does.
_SELECT_APPROVED_INCREMENTAL = text("""
    SELECT ar.id, um.university_name,
           s.previous_major, s.previous_degree_level, s.desired_degree_level,
           s.desired_course, s.preferred_countries, s.english_test_type,
           s.english_test_score, s.nationality, s.current_residence_country
    FROM approved_recommendations ar
    JOIN student_submissions s ON s.submission_id = ar.submission_id
    JOIN university_metadata um ON um.master_university_id = ar.master_university_id
    WHERE NOT (ar.embedding_model = 'gemini' AND ar.pinecone_status = 'synced')
    ORDER BY ar.id
    """)

_SELECT_APPROVED_FORCE = text("""
    SELECT ar.id, um.university_name,
           s.previous_major, s.previous_degree_level, s.desired_degree_level,
           s.desired_course, s.preferred_countries, s.english_test_type,
           s.english_test_score, s.nationality, s.current_residence_country
    FROM approved_recommendations ar
    JOIN student_submissions s ON s.submission_id = ar.submission_id
    JOIN university_metadata um ON um.master_university_id = ar.master_university_id
    ORDER BY ar.id
    """)

_MARK_APPROVED_SYNCED = text(
    "UPDATE approved_recommendations SET pinecone_status = 'synced', embedding_model = 'gemini' "
    "WHERE id = :id"
)


def _chunk_metadata(row: object) -> dict[str, str | list[str]]:
    metadata: dict[str, str | list[str]] = {
        "master_university_id": row["master_university_id"],
        "status": row["status"],
        "data_type": row["data_type"] or "",
        "source_type": row["source_type"],
        "detected_program_tags": list(row["detected_program_tags"]),
    }
    if row["source_type"] == "url":
        metadata["source_url"] = row["source_url"] or ""
    elif row["source_type"] == "pdf":
        metadata["pdf_id"] = row["pdf_id"] or ""
    return metadata


def _upsert_chunk_vectors_sync(settings: Settings, vectors: list[dict[str, object]]) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    pinecone.Index(settings.pinecone_university_index).upsert(vectors=vectors)


async def _migrate_university_chunks(
    engine: AsyncEngine,
    settings: Settings,
    embedder: Embedder,
    errors: list[str],
    on_progress: ProgressCallback,
    force: bool,
) -> tuple[int, int]:
    select_stmt = _SELECT_CHUNKS_FORCE if force else _SELECT_CHUNKS_INCREMENTAL
    async with engine.connect() as conn:
        rows = (await conn.execute(select_stmt)).mappings().all()
    migrated = 0
    on_progress("university_chunks", 0, len(rows))

    async def _process(batch: list[object]) -> None:
        values = await embedder.embed_batch(
            [row["raw_chunked_data"] for row in batch], task_type=EMBED_TASK_DOCUMENT
        )
        vectors = [
            {"id": str(row["chunk_id"]), "values": v, "metadata": _chunk_metadata(row)}
            for row, v in zip(batch, values, strict=True)
        ]
        await asyncio.to_thread(_upsert_chunk_vectors_sync, settings, vectors)
        async with engine.begin() as conn:
            await conn.execute(_MARK_CHUNK_SYNCED, [{"chunk_id": row["chunk_id"]} for row in batch])

    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            await asyncio.wait_for(_process(batch), timeout=BATCH_DEADLINE_SECONDS)
            migrated += len(batch)
        except Exception as exc:
            errors.append(
                f"university_chunks batch {start}-{start + len(batch)}: {type(exc).__name__}: {exc}"
            )
        on_progress("university_chunks", min(start + len(batch), len(rows)), len(rows))
    return len(rows), migrated


async def _migrate_alumni(
    engine: AsyncEngine,
    settings: Settings,
    embedder: Embedder,
    errors: list[str],
    on_progress: ProgressCallback,
    force: bool,
) -> tuple[int, int]:
    select_stmt = _SELECT_ALUMNI_FORCE if force else _SELECT_ALUMNI_INCREMENTAL
    async with engine.connect() as conn:
        rows = (await conn.execute(select_stmt)).mappings().all()
    migrated = 0
    on_progress("alumni", 0, len(rows))

    async def _process(batch: list[object]) -> None:
        values = await embedder.embed_batch(
            [row["raw_success_story_text"] for row in batch], task_type=EMBED_TASK_DOCUMENT
        )
        for row, v in zip(batch, values, strict=True):
            await asyncio.to_thread(_upsert_story_vector_sync, settings, row["alumni_id"], v)
        async with engine.begin() as conn:
            await conn.execute(
                _MARK_ALUMNI_SYNCED, [{"alumni_id": row["alumni_id"]} for row in batch]
            )

    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            await asyncio.wait_for(_process(batch), timeout=BATCH_DEADLINE_SECONDS)
            migrated += len(batch)
        except Exception as exc:
            errors.append(f"alumni batch {start}-{start + len(batch)}: {type(exc).__name__}: {exc}")
        on_progress("alumni", min(start + len(batch), len(rows)), len(rows))
    return len(rows), migrated


def _approved_student_payload(row: object) -> SimpleNamespace:
    english_test = None
    if row["english_test_type"] and row["english_test_score"] is not None:
        english_test = SimpleNamespace(
            test_type=row["english_test_type"], score=row["english_test_score"]
        )
    return SimpleNamespace(
        previous_major=row["previous_major"],
        previous_degree_level=row["previous_degree_level"],
        desired_degree_level=row["desired_degree_level"],
        desired_course=row["desired_course"],
        preferred_countries=row["preferred_countries"] or [],
        nationality=row["nationality"],
        current_residence_country=row["current_residence_country"],
        english_test=english_test,
    )


async def _migrate_approved_corpus(
    engine: AsyncEngine,
    settings: Settings,
    embedder: Embedder,
    errors: list[str],
    on_progress: ProgressCallback,
    force: bool,
) -> tuple[int, int]:
    select_stmt = _SELECT_APPROVED_FORCE if force else _SELECT_APPROVED_INCREMENTAL
    async with engine.connect() as conn:
        rows = (await conn.execute(select_stmt)).mappings().all()
    migrated = 0
    on_progress("approved_corpus", 0, len(rows))

    async def _process(batch: list[object]) -> None:
        texts = [
            _build_embeddable_text(_approved_student_payload(row), row["university_name"])
            for row in batch
        ]
        values = await embedder.embed_batch(texts, task_type=EMBED_TASK_DOCUMENT)
        for row, v in zip(batch, values, strict=True):
            await asyncio.to_thread(_upsert_corpus_vector_sync, settings, row["id"], v)
        async with engine.begin() as conn:
            await conn.execute(_MARK_APPROVED_SYNCED, [{"id": row["id"]} for row in batch])

    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            await asyncio.wait_for(_process(batch), timeout=BATCH_DEADLINE_SECONDS)
            migrated += len(batch)
        except Exception as exc:
            errors.append(
                f"approved_corpus batch {start}-{start + len(batch)}: {type(exc).__name__}: {exc}"
            )
        on_progress("approved_corpus", min(start + len(batch), len(rows)), len(rows))
    return len(rows), migrated


async def run_embedding_migration(
    engine: AsyncEngine,
    settings: Settings,
    on_progress: ProgressCallback | None = None,
    force: bool = False,
) -> EmbeddingMigrationReport:
    """Runs all 3 content types in sequence (one combined Gemini-key budget,
    not 3 competing ones) and returns a full report -- every batch failure is
    caught and recorded, never aborting the rest of the run, so a single bad
    batch can't silently stop the migration partway through.

    force=False (the default) skips any row already confirmed on Gemini
    (embedding_model='gemini' AND pinecone_status='synced') -- a real,
    product-owner-raised concern: re-running this should not re-burn Gemini
    calls on rows a previous run already finished. force=True is an
    explicit opt-in to reprocess everything eligible regardless."""
    progress = on_progress or _noop_progress
    embedder = get_embedder(settings)
    errors: list[str] = []
    chunks_total, chunks_migrated = await _migrate_university_chunks(
        engine, settings, embedder, errors, progress, force
    )
    alumni_total, alumni_migrated = await _migrate_alumni(
        engine, settings, embedder, errors, progress, force
    )
    approved_total, approved_migrated = await _migrate_approved_corpus(
        engine, settings, embedder, errors, progress, force
    )
    report = EmbeddingMigrationReport(
        university_chunks_total=chunks_total,
        university_chunks_migrated=chunks_migrated,
        alumni_total=alumni_total,
        alumni_migrated=alumni_migrated,
        approved_corpus_total=approved_total,
        approved_corpus_migrated=approved_migrated,
        errors=errors,
    )
    logger.info("embedding migration finished: %s", report.model_dump())
    return report
