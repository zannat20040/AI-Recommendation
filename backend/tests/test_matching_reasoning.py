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
    RankedCandidate,
    _reasoning_user_prompt,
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

    # grounding rule -- unchanged in spirit from before this rewrite
    assert "ONLY if the provided" in normalized
    assert "never guess or infer to fill a gap" in normalized
    assert "Never invent a name, contact detail, date, price" in normalized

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
    assert "not a list of disconnected facts" in normalized

    # confidence-calibration rules (round 2 of the tone refinement): the
    # prompt previously hedged uniformly even on unambiguous facts (e.g.
    # IELTS 7.0 vs. a stated 6.5 requirement) -- these guard against
    # silently losing either the confident-on-certainty rule or its
    # explicit tie-back into the grounding rule (never overclaiming)
    assert "Match your confidence to how certain" in normalized
    assert "overclaiming certainty the content doesn't support" in normalized
    assert "Open each candidate's paragraph with a clear, personalized sense" in normalized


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
