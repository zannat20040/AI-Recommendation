import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.services.llm import LLMOutputError, LLMRateLimitError
from app.services.matching_reasoning import (
    CandidateInput,
    ChunkContent,
    MatchReasoningError,
    NearMissGap,
    NearMissUniversity,
    RankedCandidate,
    _reasoning_user_prompt,
    generate_improvement_advice,
    get_alumni_story,
    get_chunks_by_ids,
    rank_candidates,
)
from app.services.widget import StudentProfilePayload

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
}


def _student(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


# ── fake engine: matches by statement identity, same pattern as
# test_alumni.py's _FakeEngine -- works cleanly here since both SQL
# statements in matching_reasoning.py are fixed constants, not
# dynamically built like matching.py's hard-filter queries. ──


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeEngine:
    def __init__(self, results: dict[Any, _FakeResult] | None = None) -> None:
        self.results = results or {}
        self.log: list[tuple[Any, dict[str, Any] | None]] = []

    def _conn(self) -> Any:
        engine = self

        class _Conn:
            async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
                engine.log.append((stmt, params))
                return engine.results.get(stmt, _FakeResult())

        return _Conn()

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self._conn()


class _Row:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)
        self._mapping = kwargs


# ── get_alumni_story ──


def test_get_alumni_story_returns_text_when_found() -> None:
    from app.services.matching_reasoning import _SELECT_STORY

    engine = _FakeEngine(
        {_SELECT_STORY: _FakeResult([_Row(raw_success_story_text="A great story.")])}
    )
    result = asyncio.run(get_alumni_story(engine, "alm-abc123"))  # type: ignore[arg-type]
    assert result == "A great story."


def test_get_alumni_story_returns_none_when_missing() -> None:
    # real-verified precondition (see matching_reasoning.py's docstring):
    # raw_success_story_text is NOT NULL at the schema level, so the only
    # way this can be missing is the row not existing at all -- not
    # "row exists, story is null."
    engine = _FakeEngine()
    result = asyncio.run(get_alumni_story(engine, "alm-does-not-exist"))  # type: ignore[arg-type]
    assert result is None


# ── get_chunks_by_ids ──


def test_get_chunks_by_ids_returns_empty_list_without_querying_for_empty_input() -> None:
    engine = _FakeEngine()
    result = asyncio.run(get_chunks_by_ids(engine, []))  # type: ignore[arg-type]
    assert result == []
    assert engine.log == []


def test_get_chunks_by_ids_maps_rows_to_chunk_content() -> None:
    from app.services.matching_reasoning import _SELECT_CHUNKS_BY_IDS

    rows = [
        _Row(
            chunk_id=1713,
            master_university_id="uni-live-greenwich",
            data_type="tuition_fees",
            raw_chunked_data="Fees text.",
        ),
        _Row(
            chunk_id=2015,
            master_university_id="uni-3a71e25314df",
            data_type=None,
            raw_chunked_data="Untyped text.",
        ),
    ]
    engine = _FakeEngine({_SELECT_CHUNKS_BY_IDS: _FakeResult(rows)})
    result = asyncio.run(get_chunks_by_ids(engine, [1713, 2015]))  # type: ignore[arg-type]
    assert result == [
        ChunkContent(
            chunk_id=1713,
            master_university_id="uni-live-greenwich",
            data_type="tuition_fees",
            raw_chunked_data="Fees text.",
        ),
        ChunkContent(
            chunk_id=2015,
            master_university_id="uni-3a71e25314df",
            data_type=None,
            raw_chunked_data="Untyped text.",
        ),
    ]


# ── rank_candidates ──


class _FakeLLM:
    model = "fake-model"

    def __init__(self, result: object | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if self._error is not None:
            raise self._error
        return self._result


def _candidate(index: int, alumni_id: str | None = None) -> CandidateInput:
    return CandidateInput(
        index=index,
        alumni_id=alumni_id,
        master_university_id="uni-live-greenwich",
        university_name="University of Greenwich",
        story="A story.",
        chunks=["chunk text"],
    )


def test_reasoning_system_prompt_preserves_grounding_rule_and_voice_rules() -> None:
    # the grounding rule is enforced by a live model's behavior, not code --
    # it has never been (and can't be) verified by a mocked unit test. This
    # is the closest thing to an automated regression guard: a future prompt
    # edit that silently drops one of these rules should fail loudly here
    # rather than only being caught by a real E2E check.
    from app.services.matching_reasoning import REASONING_SYSTEM_PROMPT

    normalized = " ".join(REASONING_SYSTEM_PROMPT.split())

    # grounding rule -- unchanged in spirit across every rewrite
    assert "ONLY if the provided" in normalized
    assert "never guess or infer to fill a gap" in normalized
    assert "Never invent a name, contact detail, date, price" in normalized
    assert "overclaiming certainty the content doesn't support" in normalized

    # student-facing second-person voice
    assert "second person" in normalized

    # the alumnus is supporting evidence, not the main subject
    assert "main subject" in normalized
    assert "not the alumnus" in normalized
    assert "SUPPORTING EVIDENCE" in normalized

    # real university_name over internal ids
    assert "real `university_name`" in normalized
    assert "internal identifiers" in normalized

    # counselor tone/curation rules (2026-07-29 refinement): a first attempt
    # at this rewrite let vague-but-jargon-free phrasing through ("meets
    # their minimum grade requirement" -- technically not a raw label, but
    # tells the student nothing) -- these guard against silently losing
    # either the label-avoidance rule OR the substance it must preserve
    assert "third-class Honours" in normalized  # a real negative-example label
    assert "keeping its real strictness level" in normalized
    assert "Curate for THIS student" in normalized

    # tone rewrite (2026-07-31): address by name + reflect real profile back
    # first -- guards against a future edit silently dropping the opening
    assert "student_profile.name" in normalized
    assert "Reflect something real and specific" in normalized
    assert "never repeat it verbatim" in normalized

    # structural rewrite (2026-07-31, round 2): itemized breakdown, not one
    # flowing paragraph -- a real student complaint that the output was too
    # vague/summary-style. Guards against silently reverting to prose.
    assert "itemized BREAKDOWN" in normalized
    assert "NOT one flowing summary paragraph" in normalized
    assert "blank line between the" in normalized
    assert "Do NOT flatten a real, named" in normalized
    assert "This is the one point that always appears in some form" in normalized
    assert "Skip this line entirely if" in normalized
    assert "whether the real figure fits" in normalized  # budget compared to student's own

    # explicit anti-jargon/anti-robotic list -- these are the literal words
    # the user reported as robotic; guard against silently losing the list
    assert '"threshold,"' in normalized
    assert '"cohort,"' in normalized
    assert '"placing you well above,"' in normalized

    # honest-advisor-not-salesperson calibration, both directions: a
    # borderline fit must not be oversold, AND a genuinely strong one must
    # not be artificially hedged either -- guards against losing either half
    assert "never a salesperson" in normalized
    assert "this one's a closer call" in normalized
    assert "should still sound like one -- confident and direct" in normalized

    # apply_url leak guard (2026-07-31): a raw URL has no place in
    # student-facing prose -- the widget renders its own separate Apply
    # link. Structural fix is apply_url being excluded from the model's
    # input entirely (see test_reasoning_user_prompt_excludes_apply_url
    # below); this is the defense-in-depth instruction alongside it.
    assert "Never write a raw URL" in normalized


def test_rank_candidates_returns_empty_list_without_calling_llm_for_no_candidates() -> None:
    llm = _FakeLLM()
    result = asyncio.run(rank_candidates(llm, _student(), []))  # type: ignore[arg-type]
    assert result == []
    assert llm.calls == []


def test_rank_candidates_maps_indices_back_to_real_ids() -> None:
    from app.services.matching_reasoning import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            ranked=[
                _RankedIndex(index=1, rank=1, justification="Best fit."),
                _RankedIndex(index=0, rank=2, justification="Second."),
            ]
        )
    )
    candidates = [_candidate(0, "alm-first"), _candidate(1, "alm-second")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    assert result == [
        RankedCandidate(
            alumni_id="alm-second",
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            rank=1,
            justification="Best fit.",
        ),
        RankedCandidate(
            alumni_id="alm-first",
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            rank=2,
            justification="Second.",
        ),
    ]


def test_rank_candidates_skips_a_hallucinated_index() -> None:
    # the model referenced an index it was never given -- never trust,
    # never invent a candidate to match it to
    from app.services.matching_reasoning import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            ranked=[
                _RankedIndex(index=0, rank=1, justification="Real."),
                _RankedIndex(index=99, rank=2, justification="Hallucinated."),
            ]
        )
    )
    candidates = [_candidate(0, "alm-only")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    assert len(result) == 1
    assert result[0].alumni_id == "alm-only"


def test_rank_candidates_backfills_an_omitted_index() -> None:
    # gemini-3.1-flash-lite is documented elsewhere as unreliable at
    # structured self-report -- if it ranks only 1 of 3 real candidates, the
    # other 2 must still come back, not vanish (same class of real bug this
    # was written to catch: "3 fetched, 1 returned").
    from app.services.matching_reasoning import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(ranked=[_RankedIndex(index=1, rank=1, justification="Best fit.")])
    )
    candidates = [
        _candidate(0, "alm-first"),
        _candidate(1, "alm-second"),
        _candidate(2, "alm-third"),
    ]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]

    assert len(result) == 3  # none lost
    assert result[0].alumni_id == "alm-second"  # the model's real ranking preserved
    assert result[0].justification == "Best fit."
    backfilled = {r.alumni_id: r for r in result[1:]}
    assert set(backfilled) == {"alm-first", "alm-third"}
    assert all(r.justification == "" for r in backfilled.values())
    assert {r.rank for r in backfilled.values()} == {2, 3}  # no rank collision with the real one


def test_rank_candidates_translates_rate_limit_error() -> None:
    llm = _FakeLLM(error=LLMRateLimitError("quota exceeded"))
    with pytest.raises(MatchReasoningError):
        asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]


def test_rank_candidates_translates_llm_output_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # gemini-3.1-flash-lite is documented elsewhere in this codebase as
    # unreliable at structured self-report -- a schema/parse failure here
    # is a real, not hypothetical, risk and must degrade the same way a
    # rate limit does, not crash the whole /matching/search request.
    llm = _FakeLLM(error=LLMOutputError("gemini returned no parsed _ReasoningResult output"))
    with caplog.at_level(logging.WARNING, logger="app.services.matching_reasoning"):
        with pytest.raises(MatchReasoningError):
            asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]
    assert any("matching reasoning call failed" in r.message for r in caplog.records)


def test_rank_candidates_translates_an_arbitrary_provider_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # real-verified via a live broken-key call: an invalid API key raises
    # google.genai.errors.ClientError (400), not one of this codebase's own
    # LLM exception types at all -- this call site must not assume a
    # failure is always shaped like LLMRateLimitError/LLMOutputError.
    llm = _FakeLLM(error=ValueError("400 INVALID_ARGUMENT: API key not valid"))
    with caplog.at_level(logging.WARNING, logger="app.services.matching_reasoning"):
        with pytest.raises(MatchReasoningError):
            asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]
    assert any("matching reasoning call failed" in r.message for r in caplog.records)


def test_reasoning_user_prompt_excludes_contact_pii() -> None:
    prompt = _reasoning_user_prompt(
        _student(email="secret@example.com", phone="+1 999 999 9999"), [_candidate(0)]
    )
    assert "secret@example.com" not in prompt
    assert "999 999 9999" not in prompt


def test_reasoning_user_prompt_includes_student_name() -> None:
    # 2026-07-31 tone rewrite: the model must be able to address the student
    # by name -- name is no longer excluded the way email/phone still are.
    prompt = _reasoning_user_prompt(_student(name="Priya Sharma"), [_candidate(0)])
    assert "Priya Sharma" in prompt


def test_reasoning_user_prompt_excludes_apply_url() -> None:
    # real finding, 2026-07-31: apply_url was being serialized into the
    # model's own input with nothing stopping it from being echoed back
    # into free-text justification -- the widget's "Apply now" button must
    # be the only place a URL is ever shown to a student. Structurally
    # excluded here rather than just relying on a system-prompt rule.
    candidate = CandidateInput(
        index=0,
        alumni_id=None,
        master_university_id="uni-live-greenwich",
        university_name="University of Greenwich",
        apply_url="https://www.gre.ac.uk/apply",
        story=None,
        chunks=["chunk text"],
    )
    prompt = _reasoning_user_prompt(_student(), [candidate])
    assert "https://www.gre.ac.uk/apply" not in prompt
    assert "gre.ac.uk" not in prompt


# ── near-miss advisor mode -- generate_improvement_advice ──


def _near_miss(uid: str, gap_field: str = "ielts") -> NearMissUniversity:
    return NearMissUniversity(
        master_university_id=uid,
        university_name=f"University {uid}",
        apply_url=None,
        gaps=[NearMissGap(field=gap_field, required=6.5, student_has=5.5, gap_fraction=0.15)],
    )


def test_generate_improvement_advice_returns_none_without_calling_llm_for_empty_list() -> None:
    llm = _FakeLLM()
    result = asyncio.run(generate_improvement_advice(llm, _student(), []))  # type: ignore[arg-type]
    assert result is None
    assert llm.calls == []


def test_generate_improvement_advice_returns_real_llm_text() -> None:
    from app.services.matching_reasoning import _ImprovementAdvice

    llm = _FakeLLM(result=_ImprovementAdvice(advice="Here's the honest gap and how to close it."))
    result = asyncio.run(
        generate_improvement_advice(llm, _student(name="Tanvir"), [_near_miss("uni-x")])  # type: ignore[arg-type]
    )
    assert result == "Here's the honest gap and how to close it."


def test_generate_improvement_advice_returns_none_on_any_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # additive, no_match-only field -- a failure here must never break the
    # response the caller already has (the honest NO_MATCH_MESSAGE), unlike
    # rank_candidates' MatchReasoningError-raising contract.
    llm = _FakeLLM(error=ValueError("simulated provider failure"))
    with caplog.at_level(logging.WARNING, logger="app.services.matching_reasoning"):
        result = asyncio.run(
            generate_improvement_advice(llm, _student(), [_near_miss("uni-x")])  # type: ignore[arg-type]
        )
    assert result is None
    assert any("improvement-advice call failed" in r.message for r in caplog.records)


def test_advisor_user_prompt_excludes_contact_pii_includes_name() -> None:
    from app.services.matching_reasoning import _advisor_user_prompt

    prompt = _advisor_user_prompt(
        _student(name="Priya Sharma", email="secret@example.com", phone="+1 999 999 9999"),
        [_near_miss("uni-x")],
    )
    assert "Priya Sharma" in prompt
    assert "secret@example.com" not in prompt
    assert "999 999 9999" not in prompt


def test_advisor_user_prompt_excludes_apply_url() -> None:
    # same real leak risk as _reasoning_user_prompt -- structurally
    # excluded rather than trusted to a system-prompt rule alone.
    from app.services.matching_reasoning import _advisor_user_prompt

    near_miss = NearMissUniversity(
        master_university_id="uni-x",
        university_name="University uni-x",
        apply_url="https://uni-x.ac.uk/apply",
        gaps=[NearMissGap(field="ielts", required=6.5, student_has=5.5, gap_fraction=0.15)],
    )
    prompt = _advisor_user_prompt(_student(), [near_miss])
    assert "https://uni-x.ac.uk/apply" not in prompt
    assert "uni-x.ac.uk" not in prompt


def test_advisor_system_prompt_bans_overselling_and_guarantees() -> None:
    from app.services.matching_reasoning import ADVISOR_SYSTEM_PROMPT

    normalized = " ".join(ADVISOR_SYSTEM_PROMPT.split())
    assert "Never claim or imply a university WILL accept" in normalized
    assert "never a promise of admission" in normalized
    assert "you are NEVER inferring, calculating, or guessing a gap yourself" in normalized
    assert "never mention a gap or a university that isn't in the list given to you" in normalized
    assert "Never write a raw URL" in normalized
