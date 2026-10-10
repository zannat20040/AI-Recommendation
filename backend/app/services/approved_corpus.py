"""3rd matching tier corpus (docs/roadmap.md §9.15) -- turns a counsellor's
APPROVED recommendation into real, searchable precedent for future
students, ahead of the generic university-wide fallback. Picked up now that
real `approved` rows exist (deferred earlier this session for exactly that
reason).

Mirrors alumni.py's own storage-split discipline closely on purpose: a real
Postgres row (`approved_recommendations`, shaped like alumni_profiles) plus
a real Pinecone embedding, `pinecone_status` tracking whether the two are
actually in sync -- see that table's own migration docstring
(b6f3e08c9a17) for why it's a new table, not student_submission_recommendations.

Both entry points here (`sync_approved_recommendation`,
`orphan_approved_recommendations_for_ai_response`) are fire-and-forget
BackgroundTasks callables -- called from the admin review route AFTER its
own response has already been built, same discipline as
student_submissions.py's persist_ai_response/persist_chat_submission:
never awaited by the request itself, never allowed to raise back into a
background task. A failure here means a real approval simply doesn't (yet)
become a searchable precedent -- it never blocks or slows the counsellor's
own approve/flag action, and never touches the ai_response/review_status
row itself.
"""

import asyncio
import logging
from uuid import uuid4

from pinecone import Pinecone
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services.gemini_embed import EMBED_TASK_DOCUMENT, get_embedder
from app.services.matching_retrieval import _query_text
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)

_SELECT_AI_RESPONSE_FOR_SYNC = text("""
    SELECT ai.submission_id, ai.response_json
    FROM student_submission_ai_responses ai
    WHERE ai.id = :ai_response_id
    """)

_SELECT_SUBMISSION_FOR_SYNC = text("""
    SELECT s.previous_major, s.previous_degree_level, s.cgpa, s.cgpa_scale,
           s.grade_descriptor, s.english_test_type, s.english_test_score,
           s.nationality, s.current_residence_country, s.desired_degree_level,
           s.desired_course, s.preferred_countries
    FROM student_submissions s
    WHERE s.submission_id = :submission_id
    """)

_SELECT_UNIVERSITY_NAME = text(
    "SELECT university_name FROM university_metadata WHERE master_university_id = :id"
)

_UPSERT_APPROVED_RECOMMENDATION = text("""
    INSERT INTO approved_recommendations (
        id, source_ai_response_id, submission_id, master_university_id,
        previous_major, previous_degree_level, cgpa_percentage, grade_descriptor,
        english_test_type, english_test_score, nationality, current_residence_country,
        pinecone_status
    ) VALUES (
        :id, :source_ai_response_id, :submission_id, :master_university_id,
        :previous_major, :previous_degree_level, :cgpa_percentage, :grade_descriptor,
        :english_test_type, :english_test_score, :nationality, :current_residence_country,
        :pinecone_status
    )
    ON CONFLICT (source_ai_response_id, master_university_id) DO UPDATE SET
        previous_major = EXCLUDED.previous_major,
        previous_degree_level = EXCLUDED.previous_degree_level,
        cgpa_percentage = EXCLUDED.cgpa_percentage,
        grade_descriptor = EXCLUDED.grade_descriptor,
        english_test_type = EXCLUDED.english_test_type,
        english_test_score = EXCLUDED.english_test_score,
        nationality = EXCLUDED.nationality,
        current_residence_country = EXCLUDED.current_residence_country,
        pinecone_status = EXCLUDED.pinecone_status
    RETURNING id
    """)

# 2026-08-16: scoped down to one candidate (AND master_university_id),
# not the whole response -- review_status is now per-university.
_SELECT_CORPUS_IDS_FOR_AI_RESPONSE = text(
    "SELECT id FROM approved_recommendations "
    "WHERE source_ai_response_id = :ai_response_id AND master_university_id = :master_university_id"
)

_MARK_ORPHANED_BY_AI_RESPONSE = text(
    "UPDATE approved_recommendations SET pinecone_status = 'orphaned' "
    "WHERE source_ai_response_id = :ai_response_id AND master_university_id = :master_university_id"
)


def _build_embeddable_text(student: StudentProfilePayload, university_name: str) -> str:
    """The corpus side of the vector search -- must live in the SAME
    semantic space as the live query embedding (matching.py's own
    `_query_text`, built from the searching student's profile), or cosine
    similarity between the two would be meaningless. Reused directly
    (never re-implemented) for exactly that reason, then one real,
    deterministic sentence about the approved university is appended --
    no LLM call, no invented narrative (unlike an alumni success story):
    the real signal this tier offers is "a counsellor already vetted this
    university for a similar student," not a fabricated outcome."""
    return (
        f"{_query_text(student)} "
        f"A counsellor reviewed and approved a recommendation for {university_name} "
        "for a student with this profile."
    )


def _upsert_corpus_vector_sync(settings: Settings, corpus_id: str, values: list[float]) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    pinecone.Index(settings.pinecone_approved_corpus_index).upsert(
        vectors=[
            {
                "id": corpus_id,
                "values": values,
                # same "id-only metadata" discipline as the alumni index
                # (CLAUDE.md) -- every real field lives in Postgres alone.
                "metadata": {"corpus_id": corpus_id},
            }
        ]
    )


async def upsert_corpus_embedding(settings: Settings, corpus_id: str, text_: str) -> None:
    embedder = get_embedder(settings)
    embeddings = await embedder.embed_batch([text_], task_type=EMBED_TASK_DOCUMENT)
    await asyncio.to_thread(_upsert_corpus_vector_sync, settings, corpus_id, embeddings[0])


async def sync_approved_recommendation(
    engine: AsyncEngine, settings: Settings, ai_response_id: int, master_university_id: str
) -> None:
    """Fired on Approve (the per-candidate review route), via BackgroundTasks.
    One `approved_recommendations` row for the ONE candidate university just
    approved -- review_status is per-university (2026-08-16), so approving
    one candidate seeds exactly one real precedent, not every candidate in
    the response at once.

    Never raises -- see this module's own docstring for why."""
    try:
        async with engine.connect() as conn:
            ai_row = (
                await conn.execute(_SELECT_AI_RESPONSE_FOR_SYNC, {"ai_response_id": ai_response_id})
            ).first()
        if ai_row is None:
            logger.warning(
                "approved-corpus sync skipped: ai_response_id=%r no longer exists", ai_response_id
            )
            return
        candidates = ai_row.response_json.get("ranked_candidates", [])
        candidate = next(
            (c for c in candidates if c.get("master_university_id") == master_university_id), None
        )
        if candidate is None:
            logger.warning(
                "approved-corpus sync skipped: university=%r is not one of ai_response_id=%r's "
                "own ranked_candidates (response_json changed or was never real)",
                master_university_id,
                ai_response_id,
            )
            return

        async with engine.connect() as conn:
            sub_row = (
                await conn.execute(
                    _SELECT_SUBMISSION_FOR_SYNC, {"submission_id": ai_row.submission_id}
                )
            ).first()
        if sub_row is None:
            logger.warning(
                "approved-corpus sync skipped: submission_id=%r no longer exists for "
                "ai_response_id=%r",
                ai_row.submission_id,
                ai_response_id,
            )
            return

        cgpa_percentage = (
            (sub_row.cgpa / sub_row.cgpa_scale) * 100
            if sub_row.cgpa is not None and sub_row.cgpa_scale
            else None
        )
        # Only the fields _query_text actually reads -- name/email/phone are
        # required by the schema but never touch the embedded text (matching
        # StudentProfilePayload's own real requirements; dummy contact
        # values, never persisted or shown anywhere).
        student = StudentProfilePayload(
            name="approved-corpus",
            email="approved-corpus@example.com",
            phone="+10000000000",
            previous_major=sub_row.previous_major or "",
            previous_degree_level=sub_row.previous_degree_level or "",
            desired_degree_level=sub_row.desired_degree_level or "",
            desired_course=sub_row.desired_course,
            preferred_countries=sub_row.preferred_countries or [],
            nationality=sub_row.nationality,
            current_residence_country=sub_row.current_residence_country,
            priority="low",
        )

        async with engine.connect() as conn:
            uni_row = (
                await conn.execute(_SELECT_UNIVERSITY_NAME, {"id": master_university_id})
            ).first()
        if uni_row is None:
            # the approved university was deleted since -- nothing real to seed
            logger.info(
                "approved-corpus sync skipped: university=%r no longer exists for "
                "ai_response_id=%r",
                master_university_id,
                ai_response_id,
            )
            return

        corpus_id = f"apr-{uuid4().hex[:12]}"
        embeddable_text = _build_embeddable_text(student, uni_row.university_name)

        pinecone_status = "synced"
        try:
            await upsert_corpus_embedding(settings, corpus_id, embeddable_text)
        except Exception as exc:
            pinecone_status = "orphaned"
            logger.warning(
                "approved-corpus embedding upsert failed for ai_response_id=%r, "
                "university=%r (%s: %s) -- row saved as orphaned, retried on next approve",
                ai_response_id,
                master_university_id,
                type(exc).__name__,
                exc,
            )

        async with engine.begin() as conn:
            await conn.execute(
                _UPSERT_APPROVED_RECOMMENDATION,
                {
                    "id": corpus_id,
                    "source_ai_response_id": ai_response_id,
                    "submission_id": ai_row.submission_id,
                    "master_university_id": master_university_id,
                    "previous_major": sub_row.previous_major,
                    "previous_degree_level": sub_row.previous_degree_level,
                    "cgpa_percentage": cgpa_percentage,
                    "grade_descriptor": sub_row.grade_descriptor,
                    "english_test_type": sub_row.english_test_type,
                    "english_test_score": sub_row.english_test_score,
                    "nationality": sub_row.nationality,
                    "current_residence_country": sub_row.current_residence_country,
                    "pinecone_status": pinecone_status,
                },
            )
    except Exception as exc:
        logger.warning(
            "approved-corpus sync failed entirely for ai_response_id=%r (%s: %s) -- "
            "the approval itself was unaffected, this precedent is simply not searchable yet",
            ai_response_id,
            type(exc).__name__,
            exc,
        )


async def orphan_approved_recommendations_for_ai_response(
    engine: AsyncEngine, ai_response_id: int, master_university_id: str
) -> None:
    """Fired on Flag (the per-candidate review route) -- a real trust/safety
    corollary of "flagged/unreviewed candidates never enter the corpus": if
    a candidate that was PREVIOUSLY approved (and thus already synced into
    the corpus) gets flagged later, its corpus row must stop being
    searchable too, or a now-disavowed recommendation would keep
    influencing future matches. Soft-delete only (pinecone_status=
    'orphaned'), same convention as alumni's own orphan handling -- the real
    Pinecone vector is left in place (no delete-on-flag path exists for this
    tier, mirroring how an orphaned alumni row's vector isn't deleted
    either), simply excluded at read time by matching.py's own
    'synced'-only hard-filter gate. 2026-08-16: scoped to this ONE
    candidate (AND master_university_id) -- flagging one university in a
    multi-candidate response must never orphan the OTHER, still-approved
    candidates' corpus rows. A no-op, not an error, when this exact
    (ai_response_id, master_university_id) pair was never approved (no
    corpus row exists for it) -- confirmed via a real row-count check, not
    assumed from the UPDATE's own silence."""
    try:
        async with engine.begin() as conn:
            existing = (
                await conn.execute(
                    _SELECT_CORPUS_IDS_FOR_AI_RESPONSE,
                    {
                        "ai_response_id": ai_response_id,
                        "master_university_id": master_university_id,
                    },
                )
            ).all()
            if not existing:
                return
            await conn.execute(
                _MARK_ORPHANED_BY_AI_RESPONSE,
                {"ai_response_id": ai_response_id, "master_university_id": master_university_id},
            )
        logger.info(
            "approved-corpus: %d row(s) orphaned for ai_response_id=%r university=%r "
            "(flagged after approval)",
            len(existing),
            ai_response_id,
            master_university_id,
        )
    except Exception as exc:
        logger.warning(
            "approved-corpus orphan-on-flag failed for ai_response_id=%r university=%r "
            "(%s: %s) -- the flag action itself was unaffected",
            ai_response_id,
            master_university_id,
            type(exc).__name__,
            exc,
        )
