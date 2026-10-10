"""One-time admin action: re-embed every already-stored university chunk /
alumni story / approved-corpus text via Gemini (app/services/gemini_embed.py)
and upsert it back into the SAME Pinecone index, at the SAME vector id --
replacing every vector built with Pinecone's hosted multilingual-e5-large
inference (2026-10 incident: that model's org-wide monthly token quota is
exhausted -- see roadmap §9.51 and gemini_embed.py's own docstring).

Deliberately processes EVERY row that SHOULD have a live vector, never just
rows currently marked pinecone_status='orphaned'. Real gap confirmed this
session: alumni_profiles had 30+ rows but the alumni Pinecone index held
only 8 vectors -- fully explained by _MARK_ALUMNI_ORPHANED already firing
correctly on embed failure (app/services/alumni.py's map_outcome), but
retry_sync.py's own per-row "Retry sync" action only ever fixes an
'orphaned' row ONE AT A TIME on request, and the SAME quota problem was
blocking every retry attempt too -- the backlog just grew, unresolved,
admin action by admin action. This migration closes that whole backlog in
one pass, AND refreshes every ALREADY-synced vector onto the new embedding
model: a Pinecone index mixing e5 and Gemini vectors would silently produce
meaningless cross-model similarity scores for any query embedded with the
other model (see matching_retrieval.py's own docstring on why query/
document embeddings must share one semantic space) -- so "already synced"
is not a reason to skip a row here, only a reason it was fine before this
migration existed.

alumni_profiles/approved_recommendations are small tables where every row
genuinely does need a live vector, so those two really are unconditional.
university_chunks is NOT -- see _SELECT_ALL_CHUNKS's own comment below for
the real, live-confirmed gap this caused (21,600+ Postgres rows vs. ~1,558
real Pinecone vectors) and the fix.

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


# Real gap found live (2026-10): university_chunks had grown to ~21,600 rows
# while the real Pinecone index held only ~1,558 vectors -- this SELECT was
# originally unconditional ("every row", see this module's own docstring),
# which is right for alumni_profiles/approved_recommendations (small tables,
# every row really does need a live vector) but wrong here: most of that
# gap is retired content that was NEVER meant to have a live vector in the
# first place -- flagged chunks (CLAUDE.md: "remove" = flag, never deleted,
# and Restore never resurrects old chunks -- see this project's own Restore
# design decision) and staging chunks already superseded by a later scrape
# (awaiting Purge). Same eligibility retry_sync.py's retry_chunk_sync
# already uses, for the exact same reason stated in its own docstring:
# flagged/superseded rows "already have a working remedy (Purge, since
# they're retired content either way)" -- re-embedding them would have
# burned real Gemini calls on content intentionally excluded from search.
_SELECT_ALL_CHUNKS = text("""
    SELECT chunk_id, master_university_id, source_type, source_url, pdf_id,
           data_type, raw_chunked_data, status,
           COALESCE(detected_program_tags, '{}') AS detected_program_tags
    FROM university_chunks
    WHERE status = 'scraped' OR (status = 'staging' AND superseded_at IS NULL)
    ORDER BY chunk_id
    """)

_MARK_CHUNK_SYNCED = text(
    "UPDATE university_chunks SET pinecone_status = 'synced' WHERE chunk_id = :chunk_id"
)

_SELECT_ALL_ALUMNI = text("""
    SELECT alumni_id, raw_success_story_text FROM alumni_profiles
    WHERE raw_success_story_text IS NOT NULL
    ORDER BY alumni_id
    """)

_MARK_ALUMNI_SYNCED = text(
    "UPDATE alumni_profiles SET pinecone_status = 'synced' WHERE alumni_id = :alumni_id"
)

# Same join sync_approved_recommendation (approved_corpus.py) uses at write
# time -- approved_recommendations itself never stores desired_degree_level/
# desired_course/preferred_countries, only student_submissions does.
_SELECT_ALL_APPROVED = text("""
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
    "UPDATE approved_recommendations SET pinecone_status = 'synced' WHERE id = :id"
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
) -> tuple[int, int]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_ALL_CHUNKS)).mappings().all()
    migrated = 0
    on_progress("university_chunks", 0, len(rows))
    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            values = await embedder.embed_batch(
                [row["raw_chunked_data"] for row in batch], task_type=EMBED_TASK_DOCUMENT
            )
            vectors = [
                {"id": str(row["chunk_id"]), "values": v, "metadata": _chunk_metadata(row)}
                for row, v in zip(batch, values, strict=True)
            ]
            await asyncio.to_thread(_upsert_chunk_vectors_sync, settings, vectors)
            async with engine.begin() as conn:
                await conn.execute(
                    _MARK_CHUNK_SYNCED, [{"chunk_id": row["chunk_id"]} for row in batch]
                )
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
) -> tuple[int, int]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_ALL_ALUMNI)).mappings().all()
    migrated = 0
    on_progress("alumni", 0, len(rows))
    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            values = await embedder.embed_batch(
                [row["raw_success_story_text"] for row in batch], task_type=EMBED_TASK_DOCUMENT
            )
            for row, v in zip(batch, values, strict=True):
                await asyncio.to_thread(_upsert_story_vector_sync, settings, row["alumni_id"], v)
            async with engine.begin() as conn:
                await conn.execute(
                    _MARK_ALUMNI_SYNCED, [{"alumni_id": row["alumni_id"]} for row in batch]
                )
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
) -> tuple[int, int]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_ALL_APPROVED)).mappings().all()
    migrated = 0
    on_progress("approved_corpus", 0, len(rows))
    for start in range(0, len(rows), MIGRATION_EMBED_BATCH_SIZE):
        batch = rows[start : start + MIGRATION_EMBED_BATCH_SIZE]
        try:
            texts = [
                _build_embeddable_text(_approved_student_payload(row), row["university_name"])
                for row in batch
            ]
            values = await embedder.embed_batch(texts, task_type=EMBED_TASK_DOCUMENT)
            for row, v in zip(batch, values, strict=True):
                await asyncio.to_thread(_upsert_corpus_vector_sync, settings, row["id"], v)
            async with engine.begin() as conn:
                await conn.execute(_MARK_APPROVED_SYNCED, [{"id": row["id"]} for row in batch])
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
) -> EmbeddingMigrationReport:
    """Runs all 3 content types in sequence (one combined Gemini-key budget,
    not 3 competing ones) and returns a full report -- every batch failure is
    caught and recorded, never aborting the rest of the run, so a single bad
    batch can't silently stop the migration partway through."""
    progress = on_progress or _noop_progress
    embedder = get_embedder(settings)
    errors: list[str] = []
    chunks_total, chunks_migrated = await _migrate_university_chunks(
        engine, settings, embedder, errors, progress
    )
    alumni_total, alumni_migrated = await _migrate_alumni(
        engine, settings, embedder, errors, progress
    )
    approved_total, approved_migrated = await _migrate_approved_corpus(
        engine, settings, embedder, errors, progress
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
