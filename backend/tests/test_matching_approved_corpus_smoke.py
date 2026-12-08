"""Smoke test: 3rd matching tier (docs/roadmap.md §9.15) against REAL
Postgres, REAL Pinecone (the new approved-recommendations index -- no
mocking of the corpus's own embed/upsert/query calls), and a real seeded
university. The LLM reasoning call at the very end of search() is mocked
(expensive/nondeterministic, and this test is about the retrieval tier, not
reasoning) -- everything upstream of it is real.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres/redis and migrations at head, plus a real
PINECONE_API_KEY.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import matching
from app.services.approved_corpus import (
    orphan_approved_recommendations_for_ai_response,
    orphan_stale_approved_recommendations,
    sync_approved_recommendation,
)
from app.services.matching_ranking import RankingResult
from app.services.widget import StudentProfilePayload

pytestmark = pytest.mark.smoke


def _async_return(value):
    async def _coro(*args, **kwargs):
        return value

    return _coro()


async def _seed_university(engine: AsyncEngine, university_id: str, name: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name, country) "
                "VALUES (:id, :name, 'United Kingdom')"
            ),
            {"id": university_id, "name": name},
        )


async def _seed_approved_submission(
    engine: AsyncEngine, submission_id: str, university_id: str
) -> int:
    """A real submission + contact + an ai_response already review_status='approved',
    with ranked_candidates pointing at the real seeded university -- exactly
    the real shape sync_approved_recommendation reads."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO student_submissions "
                "(submission_id, previous_major, previous_degree_level, cgpa, cgpa_scale, "
                " desired_degree_level, nationality, priority) "
                "VALUES (:id, 'Computer Science', 'BSc', 3.6, 4.0, 'MSc', 'Bangladesh', 'low')"
            ),
            {"id": submission_id},
        )
        await conn.execute(
            text(
                "INSERT INTO student_submission_contacts (submission_id, name, email, phone) "
                "VALUES (:id, 'Smoke Approved Corpus', 'smoke-approved-corpus@example.com', "
                "'+44 7911 000999')"
            ),
            {"id": submission_id},
        )
        response_json = (
            '{"path": "university_fallback", "ranked_candidates": '
            f'[{{"master_university_id": "{university_id}", "university_name": "Smoke Corpus Uni", '
            '"alumni_id": null, "meets_threshold": false, "rank": 1, "justification": "Real."}], '
            '"reasoning_error": null, "message": null, "improvement_advice": null, '
            '"data_quality_note": null}'
        )
        ai_response_id = (
            await conn.execute(
                text(
                    "INSERT INTO student_submission_ai_responses "
                    "(submission_id, response_json, review_status) "
                    "VALUES (:id, CAST(:response_json AS JSONB), 'approved') RETURNING id"
                ),
                {"id": submission_id, "response_json": response_json},
            )
        ).scalar_one()
    return ai_response_id


async def _cleanup(engine: AsyncEngine, submission_id: str, university_id: str, settings) -> None:
    from pinecone import Pinecone

    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT id FROM approved_recommendations WHERE submission_id = :id"),
                {"id": submission_id},
            )
        ).all()
        await conn.execute(
            text("DELETE FROM student_submissions WHERE submission_id = :id"), {"id": submission_id}
        )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    if rows:
        pinecone = Pinecone(api_key=settings.pinecone_api_key)
        pinecone.Index(settings.pinecone_approved_corpus_index).delete(ids=[r.id for r in rows])
    await engine.dispose()


async def _scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-approved-{uuid4().hex[:8]}"
    submission_id = f"sub-smoke-approved-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id, "Smoke Corpus Uni")
        ai_response_id = await _seed_approved_submission(engine, submission_id, university_id)

        # ── real sync: real Postgres write + real Pinecone embed/upsert ──
        await sync_approved_recommendation(engine, settings, ai_response_id, university_id)

        async with engine.connect() as conn:
            corpus_row = (
                await conn.execute(
                    text(
                        "SELECT master_university_id, cgpa_percentage, pinecone_status "
                        "FROM approved_recommendations WHERE source_ai_response_id = :id"
                    ),
                    {"id": ai_response_id},
                )
            ).first()
        assert corpus_row is not None, "sync_approved_recommendation must write a real row"
        assert corpus_row.master_university_id == university_id
        assert corpus_row.cgpa_percentage == pytest.approx(90.0)  # real 3.6/4.0 * 100
        assert corpus_row.pinecone_status == "synced"  # real embedding upsert succeeded

        # ── real end-to-end search(): a similar student should surface
        # this exact real precedent via the new tier. The alumni tier is
        # mocked to empty here -- NOT because it's unreliable, but because
        # this test isolates the approved-corpus tier specifically; the
        # real system-wide alumnus (Bangladesh/CS) legitimately outranks it
        # in a real run, which is correct precedence (proven separately by
        # test_compute_path_never_attempts_approved_tier_when_alumni_already_fills_three).
        monkeypatch.setattr(
            matching,
            "_hard_filter_alumni_candidates",
            lambda engine_, student_: _async_return({}),
        )
        monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings_: object())

        async def _fake_rank(llm, student, candidates):
            return RankingResult(
                opening_message="",
                ranked_candidates=[],
                closing_advice="",
            )

        monkeypatch.setattr(matching, "rank_candidates", _fake_rank)

        similar_student = StudentProfilePayload(
            name="Smoke Similar Student",
            email="smoke-similar@example.com",
            phone="+1 000 000 0001",
            previous_major="Computer Science",
            previous_degree_level="BSc",
            cgpa=3.7,
            cgpa_scale=4.0,
            desired_degree_level="MSc",
            nationality="Bangladesh",
            priority="low",
        )
        # search_cache is exercised elsewhere; avoid a real cache dependency here
        path, candidates, _qualifying_ids = await matching._compute_path_and_candidates(
            engine, settings, similar_student
        )

        assert path == "approved_prior_suggestion"
        assert any(c.master_university_id == university_id for c in candidates)
        matched = next(c for c in candidates if c.master_university_id == university_id)
        assert matched.alumni_id is None  # never alumni-backed
        assert matched.story is None  # never a fabricated narrative
        # 3.7/4.0=92.5% vs the seeded precedent's real 90% -- within the
        # real 10-point margin, so this SHOULD read as a genuine close match
        assert matched.meets_threshold is True

        # ── flag-after-approve: real orphan-on-flag path ──
        await orphan_approved_recommendations_for_ai_response(engine, ai_response_id, university_id)
        async with engine.connect() as conn:
            after_flag = (
                await conn.execute(
                    text(
                        "SELECT pinecone_status FROM approved_recommendations "
                        "WHERE source_ai_response_id = :id"
                    ),
                    {"id": ai_response_id},
                )
            ).first()
        assert after_flag.pinecone_status == "orphaned"

        # confirm the now-orphaned row no longer surfaces
        path_after_flag, candidates_after_flag, _ = await matching._compute_path_and_candidates(
            engine, settings, similar_student
        )
        assert not any(c.master_university_id == university_id for c in candidates_after_flag)
    finally:
        await _cleanup(engine, submission_id, university_id, settings)


def test_approved_recommendation_real_sync_and_real_search_surfacing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario(monkeypatch))


async def _staleness_scenario() -> None:
    """2026-10: a university's own requirement fields can change after a
    counsellor already approved a recommendation for it -- this is the
    real end-to-end proof that orphan_stale_approved_recommendations
    (called from cutover.py/metadata_delta.py/universities.py whenever a
    requirement field is actually written) correctly re-checks the
    recommended student's OWN already-stored cgpa_percentage against the
    university's CURRENT requirement (no snapshot -- the student's own
    numbers never change after approval), auto-orphans a row that no
    longer clears the bar, leaves a genuinely-unaffected row alone, and a
    fresh re-approval un-orphans it."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-stale-{uuid4().hex[:8]}"
    submission_id = f"sub-smoke-stale-{uuid4().hex[:8]}"
    try:
        await _seed_university(engine, university_id, "Smoke Staleness Uni")
        async with engine.begin() as conn:
            # below the seeded submission's own real 3.6/4.0=90% cgpa
            await conn.execute(
                text(
                    "UPDATE university_metadata SET min_cgpa_required = 65 "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        ai_response_id = await _seed_approved_submission(engine, submission_id, university_id)

        await sync_approved_recommendation(engine, settings, ai_response_id, university_id)
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id, cgpa_percentage, pinecone_status FROM approved_recommendations "
                        "WHERE source_ai_response_id = :id"
                    ),
                    {"id": ai_response_id},
                )
            ).first()
        assert row is not None
        corpus_id = row.id
        assert row.cgpa_percentage == pytest.approx(90.0)  # real 3.6/4.0 * 100
        assert row.pinecone_status == "synced"

        # a write that changes nothing relevant (still well below the
        # student's own 90%) must never orphan
        stale_ids = await orphan_stale_approved_recommendations(engine, university_id)
        assert stale_ids == []
        async with engine.connect() as conn:
            still_synced = (
                await conn.execute(
                    text("SELECT pinecone_status FROM approved_recommendations WHERE id = :id"),
                    {"id": corpus_id},
                )
            ).scalar_one()
        assert still_synced == "synced"

        # a REAL requirement change (what cutover/resolve_pending_field/
        # universities.update_requirements would have just written) pushes
        # the bar PAST this recommendation's own real 90% cgpa
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE university_metadata SET min_cgpa_required = 95 "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        stale_ids = await orphan_stale_approved_recommendations(engine, university_id)
        assert stale_ids == [corpus_id]
        async with engine.connect() as conn:
            now_orphaned = (
                await conn.execute(
                    text("SELECT pinecone_status FROM approved_recommendations WHERE id = :id"),
                    {"id": corpus_id},
                )
            ).scalar_one()
        assert now_orphaned == "orphaned"

        # the requirement drops back below 90% again, THEN a fresh
        # re-approval (the real "counsellor re-confirms it still holds"
        # path) re-syncs it -- same ON CONFLICT UPDATE
        # sync_approved_recommendation already used for the Approve action
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE university_metadata SET min_cgpa_required = 65 "
                    "WHERE master_university_id = :id"
                ),
                {"id": university_id},
            )
        await sync_approved_recommendation(engine, settings, ai_response_id, university_id)
        async with engine.connect() as conn:
            resynced_status = (
                await conn.execute(
                    text("SELECT pinecone_status FROM approved_recommendations WHERE id = :id"),
                    {"id": corpus_id},
                )
            ).scalar_one()
        assert resynced_status == "synced"
    finally:
        await _cleanup(engine, submission_id, university_id, settings)


def test_orphan_stale_approved_recommendations_real_postgres() -> None:
    asyncio.run(_staleness_scenario())
