"""Sprint 8 Part A: Redis cache for matching.py's pre-reasoning result.

Real Redis for anything testing actual cache/get/set/invalidation behavior
(this session's established preference for real infra over mocks on
anything cache/invalidation-related, where subtle bugs are exactly what a
mock papers over) -- pure unit tests only for cache_key's own hashing
logic, which needs no infra at all.
"""

import asyncio
import re
from pathlib import Path
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.services import matching, search_cache, universities
from app.services.matching_ranking import CandidateInput, RankingResult
from app.services.universities import UniversityRequirementsPatch
from app.services.widget import StudentProfilePayload

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
    "priority": "low",
}


def _student(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


def _student_json(student: StudentProfilePayload) -> str:
    return student.model_dump_json(exclude=search_cache.FIELDS_NOT_IN_KEY)


def _real_redis() -> Redis:
    return Redis.from_url(Settings().redis_url)


# ── cache_key: pure, no infra ──


def test_cache_key_excludes_contact_pii() -> None:
    # two different people, identical academic profile -- must share a key,
    # or two students with the same major/cgpa/etc. (or the same student
    # re-submitting) would never share a cache hit for no real reason
    a = _student(name="Alice", email="alice@example.com", phone="+1 111 111 1111")
    b = _student(name="Bob", email="bob@example.com", phone="+1 222 222 2222")
    assert search_cache.cache_key(_student_json(a)) == search_cache.cache_key(_student_json(b))


def test_cache_key_differs_for_different_academic_profiles() -> None:
    a = _student(previous_major="Computer Science")
    b = _student(previous_major="Economics")
    assert search_cache.cache_key(_student_json(a)) != search_cache.cache_key(_student_json(b))


def test_cache_key_is_stable_and_prefixed() -> None:
    student = _student()
    key1 = search_cache.cache_key(_student_json(student))
    key2 = search_cache.cache_key(_student_json(student))
    assert key1 == key2
    assert key1.startswith("search:")


def test_cache_key_ignores_submission_id_and_priority() -> None:
    a = _student(submission_id="sub-aaaaaaaaaaaa", priority="high")
    b = _student(submission_id="sub-bbbbbbbbbbbb", priority="low")
    assert search_cache.cache_key(_student_json(a)) == search_cache.cache_key(_student_json(b))


def test_matching_never_reads_a_field_that_is_left_out_of_the_cache_key() -> None:
    # If matching starts using one of these, two students would wrongly share results.
    services = Path(matching.__file__).parent
    fields = "|".join(sorted(search_cache.FIELDS_NOT_IN_KEY))
    reads = re.compile(rf"\bstudent\.({fields})\b")
    offenders = [
        p.name for p in services.glob("matching*.py") if reads.search(p.read_text("utf-8"))
    ]
    assert offenders == []


def test_second_student_with_the_same_profile_reuses_candidates_but_ranks_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    computed: list[str | None] = []
    ranked_for: list[str | None] = []

    async def fake_compute(engine: object, settings: object, student: StudentProfilePayload):
        computed.append(student.submission_id)
        return "university_fallback", [], set()

    async def fake_finalize(engine, settings, student, path, candidates):
        ranked_for.append(student.submission_id)
        return path

    monkeypatch.setattr(matching, "_compute_path_and_candidates", fake_compute)
    monkeypatch.setattr(matching, "_finalize", fake_finalize)
    major = f"Cache Share Test {uuid4().hex}"  # unique, so no earlier entry can exist
    first = _student(previous_major=major, submission_id="sub-first0000001", name="Alice")
    second = _student(previous_major=major, submission_id="sub-second000002", name="Bob")

    async def _scenario() -> None:
        redis = _real_redis()
        try:
            await matching.search(object(), object(), redis, first)  # type: ignore[arg-type]
            await matching.search(object(), object(), redis, second)  # type: ignore[arg-type]
        finally:
            await redis.delete(search_cache.cache_key(_student_json(first)))
            await redis.aclose()

    asyncio.run(_scenario())

    assert computed == ["sub-first0000001"]
    assert ranked_for == ["sub-first0000001", "sub-second000002"]


# ── get/set/invalidate_university round trip -- real Redis ──


def test_get_set_round_trip_real_redis() -> None:
    async def _scenario() -> None:
        redis = _real_redis()
        key = f"search:test-{uuid4().hex}"
        candidates = [
            CandidateInput(
                index=0,
                alumni_id="alm-x",
                source="alumni",
                master_university_id="uni-x",
                university_name="Uni X",
                story="s",
                chunks=["c"],
            )
        ]
        try:
            assert await search_cache.get(redis, key) is None  # miss before any write
            await search_cache.set(redis, key, "alumni_precedent", candidates, {"uni-x"})
            cached = await search_cache.get(redis, key)
            assert cached is not None
            path, got_candidates = cached
            assert path == "alumni_precedent"
            assert got_candidates == candidates
        finally:
            await redis.delete(key, "univ:uni-x:index")
            await redis.aclose()

    asyncio.run(_scenario())


def test_invalidate_all_drops_every_search_key_and_index_real_redis() -> None:
    async def _scenario() -> None:
        redis = _real_redis()
        key_a = f"search:test-{uuid4().hex}"
        key_b = f"search:test-{uuid4().hex}"
        unrelated = f"unrelated:test-{uuid4().hex}"
        try:
            await search_cache.set(redis, key_a, "no_match", [], {"uni-p"})
            await search_cache.set(redis, key_b, "no_match", [], {"uni-q"})
            await redis.set(unrelated, "keep me")

            await search_cache.invalidate_all(redis)

            assert await redis.exists(key_a) == 0
            assert await redis.exists(key_b) == 0
            assert await redis.exists("univ:uni-p:index") == 0
            assert await redis.exists("univ:uni-q:index") == 0
            assert await redis.exists(unrelated) == 1  # only the search cache is touched
        finally:
            await redis.delete(key_a, key_b, unrelated, "univ:uni-p:index", "univ:uni-q:index")
            await redis.aclose()

    asyncio.run(_scenario())


def test_invalidate_university_deletes_indexed_search_keys_real_redis() -> None:
    async def _scenario() -> None:
        redis = _real_redis()
        key = f"search:test-{uuid4().hex}"
        try:
            await search_cache.set(redis, key, "no_match", [], {"uni-y"})
            assert await redis.exists(key) == 1
            assert await redis.exists("univ:uni-y:index") == 1

            await search_cache.invalidate_university(redis, "uni-y")

            assert await redis.exists(key) == 0
            assert await redis.exists("univ:uni-y:index") == 0
            assert await search_cache.get(redis, key) is None
        finally:
            await redis.delete(key, "univ:uni-y:index")
            await redis.aclose()

    asyncio.run(_scenario())


def test_invalidate_university_does_not_touch_a_different_universitys_cached_key_real_redis() -> (
    None
):
    async def _scenario() -> None:
        redis = _real_redis()
        key_a = f"search:test-{uuid4().hex}"
        key_b = f"search:test-{uuid4().hex}"
        try:
            # key_a's computation considered BOTH uni-p and uni-q; key_b only uni-q
            await search_cache.set(redis, key_a, "university_fallback", [], {"uni-p", "uni-q"})
            await search_cache.set(redis, key_b, "university_fallback", [], {"uni-q"})

            await search_cache.invalidate_university(redis, "uni-p")

            assert await search_cache.get(redis, key_a) is None  # invalidated via uni-p
            assert await search_cache.get(redis, key_b) is not None  # never linked to uni-p
        finally:
            await redis.delete(key_a, key_b, "univ:uni-p:index", "univ:uni-q:index")
            await redis.aclose()

    asyncio.run(_scenario())


# ── real QA scenario from the roadmap: update a fee, re-query, confirm the
# fresh (not stale) value -- real Postgres + real Redis, Pinecone mocked
# (same shape as test_cutover_smoke.py: "Pinecone is mocked; every database
# write is real"). Excluded from the default run; use `pytest -m smoke`. ──


def _async_return(value: object) -> object:
    async def _coro(*args: object, **kwargs: object) -> object:
        return value

    return _coro()


async def _seed_university(engine: AsyncEngine, university_id: str, fee: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata "
                "(master_university_id, university_name, country, average_tuition_fee_annual_gbp) "
                "VALUES (:id, 'Cache Smoke University', 'United Kingdom', :fee)"
            ),
            {"id": university_id, "fee": fee},
        )


async def _cleanup_university(engine: AsyncEngine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


@pytest.mark.smoke
def test_fee_update_invalidates_the_cache_and_the_next_query_reflects_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import matching, matching_near_miss

    async def _scenario() -> None:
        settings = Settings()
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        redis = _real_redis()
        university_id = f"uni-cache-smoke-{uuid4().hex[:8]}"
        student = _student(preferred_countries=["United Kingdom"], budget_annual_gbp=15000)
        key = search_cache.cache_key(_student_json(student))

        def fake_query_universities_raw_sync(settings: object, emb: object, ids: list[str]) -> list:
            class _M:
                def __init__(self, id_: str, score: float, uid: str) -> None:
                    self.id = id_
                    self.score = score
                    self.metadata = {"master_university_id": uid}

            return [_M("1", 0.99, university_id)] if university_id in ids else []

        async def _fake_embed(settings: object, text_: str) -> list[float]:
            return [0.0]

        monkeypatch.setattr(matching, "_embed_query", _fake_embed)
        monkeypatch.setattr(
            matching, "_query_universities_raw_sync", fake_query_universities_raw_sync
        )
        # real, confirmed gap (2026-08-01): this test never mocked the
        # ALUMNI-index query -- harmless as long as the shared dev DB had
        # zero real alumni matching this test's hard-coded student profile,
        # but a real alumnus added later that DOES match (a real UK-admitted
        # student, no fee/CGPA/IELTS requirements set on that university)
        # sent this test's dimension-1 [0.0] stub embedding straight to the
        # real Pinecone alumni index -- a genuine 1024-dim index, hence the
        # real "Vector dimension 1 does not match the dimension of the
        # index 1024" error. This test is about the UNIVERSITY-fallback
        # cache path specifically, so an empty alumni result is correct here,
        # not just a workaround.
        monkeypatch.setattr(matching, "_query_alumni_candidates_sync", lambda *a, **kw: [])
        # same gap, different tier (this session, 2026-08-14): the approved-
        # recommendations tier was never mocked either -- real approved-corpus
        # data now exists in the dev DB matching this test's hardcoded student
        # profile, sending the dimension-1 [0.0] stub to that real 1024-dim
        # index too. This test is about the UNIVERSITY-fallback cache path
        # specifically, so an empty approved-recommendations result is correct
        # here, not just a workaround.
        monkeypatch.setattr(matching, "_query_approved_recommendations_sync", lambda *a, **kw: [])
        # a THIRD, distinct gap found while fixing the above two (this
        # session, 2026-08-14): matching_near_miss.py imports its own
        # _query_universities_raw_sync directly from matching_retrieval --
        # a separate module-level name binding that patching matching.py's
        # own copy does NOT affect. The second search() call below hits
        # path="no_match", which runs _find_near_miss_universities
        # (matching_near_miss.py) for improvement-advice -- unmocked, so it
        # sent the same dimension-1 stub to the real 1024-dim university
        # index. Reuses the same fake as the main tier's mock -- same
        # "real match only for this test's own university_id" behavior is
        # correct here too.
        monkeypatch.setattr(
            matching_near_miss, "_query_universities_raw_sync", fake_query_universities_raw_sync
        )
        monkeypatch.setattr(matching, "_fetch_grounding_chunks", lambda *a, **kw: _async_return([]))
        monkeypatch.setattr(matching, "get_shared_structured_llm", lambda settings: object())
        monkeypatch.setattr(
            matching,
            "rank_candidates",
            lambda llm, student, candidates: _async_return(
                RankingResult(
                    opening_message="",
                    ranked_candidates=[
                        matching.RankedCandidate(
                            alumni_id=None,
                            master_university_id=c.master_university_id,
                            university_name=c.university_name,
                            rank=i + 1,
                            justification="ok",
                        )
                        for i, c in enumerate(candidates)
                    ],
                    closing_advice="",
                )
            ),
        )

        try:
            await _seed_university(engine, university_id, fee=10000)  # under the 15000 budget

            first = await matching.search(engine, settings, redis, student)
            assert first.path == "university_fallback"
            assert first.ranked_candidates[0].master_university_id == university_id

            # raise the fee ABOVE the student's budget -- a real write via the
            # real service function, so this exercises real invalidation, not
            # a hand-crafted Redis DEL
            await universities.update_requirements(
                engine,
                redis,
                university_id,
                UniversityRequirementsPatch(average_tuition_fee_annual_gbp=20000),
            )

            second = await matching.search(engine, settings, redis, student)
            # the university no longer clears the (now real, re-computed)
            # hard filter -- a stale cache would incorrectly still return it
            assert second.path == "no_match"
        finally:
            await redis.delete(key, f"univ:{university_id}:index")
            await redis.aclose()
            await _cleanup_university(engine, university_id)

    asyncio.run(_scenario())
