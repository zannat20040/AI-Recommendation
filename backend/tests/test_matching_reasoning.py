import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.services.llm import LLMOutputError, LLMRateLimitError
from app.services.matching_advisor import (
    NearMissGap,
    NearMissUniversity,
    generate_improvement_advice,
)
from app.services.matching_content_fetch import ChunkContent, get_alumni_story, get_chunks_by_ids
from app.services.matching_ranking import (
    CandidateInput,
    MatchReasoningError,
    RankedCandidate,
    _reasoning_user_prompt,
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
    "priority": "low",
}


def _student(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


# ── fake engine: matches by statement identity, same pattern as
# test_alumni.py's _FakeEngine -- works cleanly here since both SQL
# statements in matching_content_fetch.py are fixed constants, not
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
    from app.services.matching_content_fetch import _SELECT_STORY

    engine = _FakeEngine(
        {_SELECT_STORY: _FakeResult([_Row(raw_success_story_text="A great story.")])}
    )
    result = asyncio.run(get_alumni_story(engine, "alm-abc123"))  # type: ignore[arg-type]
    assert result == "A great story."


def test_get_alumni_story_returns_none_when_missing() -> None:
    # real-verified precondition (see matching_content_fetch.py's docstring):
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
    from app.services.matching_content_fetch import _SELECT_CHUNKS_BY_IDS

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

    def __init__(
        self,
        result: object | None = None,
        error: Exception | None = None,
        results: list[object] | None = None,
    ) -> None:
        # `results` (sequenced, one per call -- repeats the last one once
        # exhausted) is for the confidence-voice retry tests below, which
        # need call 1 and call 2 to return genuinely different LLM output.
        # `result` (single, static) covers every other existing test here.
        self._result = result
        self._results = results
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if self._error is not None:
            raise self._error
        if self._results is not None:
            index = min(len(self.calls) - 1, len(self._results) - 1)
            return self._results[index]
        return self._result


def _candidate(index: int, alumni_id: str | None = None) -> CandidateInput:
    return CandidateInput(
        index=index,
        alumni_id=alumni_id,
        source="alumni" if alumni_id is not None else "fallback",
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
    from app.services.matching_ranking import REASONING_SYSTEM_PROMPT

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
    assert "Reflect something real and positive" in normalized

    # structural rewrite (2026-07-31, round 2): itemized breakdown, not one
    # flowing paragraph -- a real student complaint that the output was too
    # vague/summary-style. Guards against silently reverting to prose.
    assert "itemized BREAKDOWN" in normalized
    assert "NOT one flowing summary paragraph" in normalized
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

    # scholarship context-only mention (2026-07-31): only when the student
    # asked (scholarship_required) AND this candidate genuinely has one
    # (scholarship_available) -- never a forced negative statement, and
    # never mentioned at all when the student didn't ask. Guards against a
    # future edit silently dropping the omission half of this rule.
    assert "scholarship_required" in normalized
    assert "scholarship_available" in normalized
    assert "say NOTHING about scholarships" in normalized

    # response-structure split (2026-07-31, round 3): opening_message and
    # closing_advice are whole-response fields, written once, never per
    # candidate -- guards against a future edit silently collapsing them
    # back into each candidate's own justification.
    assert "OPENING MESSAGE (once, whole response)" in normalized
    assert "CLOSING ADVICE (once, whole response)" in normalized
    assert "never blend them together" in normalized
    assert "content inside a candidate's own breakdown" in normalized
    assert "NOT an opening greeting or closing wrap-up" in normalized

    # meets_threshold fill-to-target (2026-07-31, round 3, Part A): real
    # investigation confirmed false is now the PRIMARY case, not a rare
    # edge case -- guards against the hedged voice silently being treated
    # as an afterthought, and against ever calling it a rejection.
    assert "meets_threshold" in normalized
    assert "not a rare edge case" in normalized
    assert "never say the student" in normalized
    assert "doesn't qualify" in normalized

    # required per-candidate "Overall fit" line (added after real
    # verification showed the hedge wasn't landing anywhere concrete in
    # the per-candidate breakdown itself, only in the whole-response
    # closing) -- guards against silently losing its own dedicated,
    # always-present home for the meets_threshold framing.
    assert "Overall fit for THIS candidate: ALWAYS present, never skipped" in normalized
    assert "stays exactly as factual and complete as any meets_threshold=true" in normalized

    # real bug fix (2026-07-31, round 4): a real alumni-backed
    # meets_threshold=true candidate with thin course-level content got a
    # hedged "Overall fit" line despite being a confirmed match -- guards
    # against silently losing the hard ban on borrowing false's hedging
    # voice for a true candidate, and the alumni-precedent confidence
    # anchor for thin-content true candidates.
    assert "HARD RULE, no exceptions" in normalized
    assert "must NEVER contain hedging language reserved for" in normalized
    assert "is never framed as merely" in normalized
    assert "anchor the confidence there instead of in course" in normalized
    assert "This hedging voice belongs ONLY here" in normalized

    # data_quality_note (roadmap.md §9.17): the complementary LLM-based
    # gibberish check -- guards against silently losing the field's own
    # existence in the prompt, AND the critical distinction that a weak-
    # but-real answer must never trigger it.
    assert "DATA QUALITY NOTE" in normalized
    assert "data_quality_note" in normalized
    assert "Leave `data_quality_note` unset in the normal case" in normalized
    assert "must NEVER set data_quality_note" in normalized
    assert "unfamiliarity is not evidence of nonsense" in normalized
    assert "When in doubt, leave it unset" in normalized


def test_rank_candidates_returns_empty_result_without_calling_llm_for_no_candidates() -> None:
    llm = _FakeLLM()
    result = asyncio.run(rank_candidates(llm, _student(), []))  # type: ignore[arg-type]
    assert result.ranked_candidates == []
    assert result.opening_message == ""
    assert result.closing_advice == ""
    assert llm.calls == []


def test_rank_candidates_maps_indices_back_to_real_ids() -> None:
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Hi there, real opening.",
            opening_message_shallow="Hi there, shallow opening.",
            ranked=[
                _RankedIndex(
                    index=1, rank=1, justification="Best fit.", justification_shallow="Best."
                ),
                _RankedIndex(
                    index=0, rank=2, justification="Second.", justification_shallow="2nd."
                ),
            ],
            closing_advice="Real closing advice.",
            closing_advice_shallow="Shallow closing advice.",
        )
    )
    candidates = [_candidate(0, "alm-first"), _candidate(1, "alm-second")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    assert result.opening_message == "Hi there, real opening."
    assert result.closing_advice == "Real closing advice."
    assert result.ranked_candidates == [
        RankedCandidate(
            alumni_id="alm-second",
            source="alumni",
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            rank=1,
            justification="Best fit.",
            justification_shallow="Best.",
        ),
        RankedCandidate(
            alumni_id="alm-first",
            source="alumni",
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            rank=2,
            justification="Second.",
            justification_shallow="2nd.",
        ),
    ]


def test_rank_candidates_threads_extra_fields_onto_ranked_candidate() -> None:
    # 2026-07-31: scholarship_available/meets_threshold both flow
    # CandidateInput -> RankedCandidate exactly like apply_url/
    # university_name, for both the model-ranked path and the
    # omitted-index backfill path.
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Opening.",
            opening_message_shallow="Opening (shallow).",
            ranked=[
                _RankedIndex(
                    index=0, rank=1, justification="Good fit.", justification_shallow="Good."
                )
            ],
            closing_advice="Closing.",
            closing_advice_shallow="Closing (shallow).",
        )
    )
    candidates = [
        CandidateInput(
            index=0,
            alumni_id="alm-x",
            source="alumni",
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            scholarship_available=True,
            meets_threshold=True,
            story="A story.",
            chunks=["chunk text"],
        ),
        CandidateInput(
            index=1,
            alumni_id="alm-y",
            source="alumni",
            master_university_id="uni-other",
            university_name="Other University",
            scholarship_available=False,
            meets_threshold=False,
            story="A story.",
            chunks=["chunk text"],
        ),
    ]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    by_id = {r.alumni_id: r for r in result.ranked_candidates}
    assert by_id["alm-x"].scholarship_available is True  # ranked by the model
    assert by_id["alm-y"].scholarship_available is False  # backfilled
    assert by_id["alm-x"].meets_threshold is True
    assert (
        by_id["alm-y"].meets_threshold is False
    )  # meets_threshold also threads through the backfill path


def test_rank_candidates_threads_data_quality_note_through() -> None:
    # roadmap.md §9.17: the complementary LLM-based check, sourced from the
    # SAME single reasoning call -- confirms the field actually threads
    # through rank_candidates() into RankingResult, not just declared on
    # the schema and forgotten.
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Opening.",
            opening_message_shallow="Opening (shallow).",
            ranked=[
                _RankedIndex(
                    index=0, rank=1, justification="Good fit.", justification_shallow="Good."
                )
            ],
            closing_advice="Closing.",
            closing_advice_shallow="Closing (shallow).",
            data_quality_note="Some of the information in your profile doesn't look valid.",
        )
    )
    result = asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]
    assert result.data_quality_note == "Some of the information in your profile doesn't look valid."


def test_rank_candidates_data_quality_note_defaults_to_none() -> None:
    # the normal, real-data case -- must stay None, not force-generated
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Opening.",
            opening_message_shallow="Opening (shallow).",
            ranked=[
                _RankedIndex(
                    index=0, rank=1, justification="Good fit.", justification_shallow="Good."
                )
            ],
            closing_advice="Closing.",
            closing_advice_shallow="Closing (shallow).",
        )
    )
    result = asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]
    assert result.data_quality_note is None


def test_rank_candidates_skips_a_hallucinated_index() -> None:
    # the model referenced an index it was never given -- never trust,
    # never invent a candidate to match it to
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Opening.",
            opening_message_shallow="Opening (shallow).",
            ranked=[
                _RankedIndex(
                    index=0, rank=1, justification="Real.", justification_shallow="Real (s)."
                ),
                _RankedIndex(
                    index=99,
                    rank=2,
                    justification="Hallucinated.",
                    justification_shallow="Hallucinated (s).",
                ),
            ],
            closing_advice="Closing.",
            closing_advice_shallow="Closing (shallow).",
        )
    )
    candidates = [_candidate(0, "alm-only")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    assert len(result.ranked_candidates) == 1
    assert result.ranked_candidates[0].alumni_id == "alm-only"


def test_rank_candidates_backfills_an_omitted_index() -> None:
    # gemini-3.1-flash-lite is documented elsewhere as unreliable at
    # structured self-report -- if it ranks only 1 of 3 real candidates, the
    # other 2 must still come back, not vanish (same class of real bug this
    # was written to catch: "3 fetched, 1 returned").
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    llm = _FakeLLM(
        result=_ReasoningResult(
            opening_message="Opening.",
            opening_message_shallow="Opening (shallow).",
            ranked=[
                _RankedIndex(
                    index=1, rank=1, justification="Best fit.", justification_shallow="Best."
                )
            ],
            closing_advice="Closing.",
            closing_advice_shallow="Closing (shallow).",
        )
    )
    candidates = [
        _candidate(0, "alm-first"),
        _candidate(1, "alm-second"),
        _candidate(2, "alm-third"),
    ]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]
    ranked = result.ranked_candidates

    assert len(ranked) == 3  # none lost
    assert ranked[0].alumni_id == "alm-second"  # the model's real ranking preserved
    assert ranked[0].justification == "Best fit."
    backfilled = {r.alumni_id: r for r in ranked[1:]}
    assert set(backfilled) == {"alm-first", "alm-third"}
    assert all(r.justification == "" for r in backfilled.values())
    assert all(r.justification_shallow == "" for r in backfilled.values())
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
    with caplog.at_level(logging.WARNING, logger="app.services.matching_ranking"):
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
    with caplog.at_level(logging.WARNING, logger="app.services.matching_ranking"):
        with pytest.raises(MatchReasoningError):
            asyncio.run(rank_candidates(llm, _student(), [_candidate(0, "alm-x")]))  # type: ignore[arg-type]
    assert any("matching reasoning call failed" in r.message for r in caplog.records)


# ── confidence-voice hard rule (2026-07-31, round 4): a real, reproduced
# bug where a meets_threshold=true candidate got meets_threshold=false's
# hedging phrasing anyway -- never trust the model's self-report here,
# detect deterministically and retry once, then deterministically correct ──


def _violating_result(index: int = 0):
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    return _ReasoningResult(
        opening_message="Opening.",
        opening_message_shallow="Opening (shallow).",
        ranked=[
            _RankedIndex(
                index=index,
                rank=1,
                justification=(
                    "Real course line.\nThis is more of a stretch than a confirmed match, "
                    "but genuinely worth knowing about."
                ),
                justification_shallow="This is more of a stretch than a confirmed match.",
            )
        ],
        closing_advice="Closing.",
        closing_advice_shallow="Closing (shallow).",
    )


def _compliant_result(index: int = 0):
    from app.services.matching_ranking import _RankedIndex, _ReasoningResult

    return _ReasoningResult(
        opening_message="Opening.",
        opening_message_shallow="Opening (shallow).",
        ranked=[
            _RankedIndex(
                index=index,
                rank=1,
                justification="Real course line.\nThis is a strong, confirmed match for you.",
                justification_shallow="This is a strong, confirmed match for you.",
            )
        ],
        closing_advice="Closing.",
        closing_advice_shallow="Closing (shallow).",
    )


def test_rank_candidates_retries_once_when_confidence_voice_is_violated() -> None:
    llm = _FakeLLM(results=[_violating_result(), _compliant_result()])
    candidates = [_candidate(0, "alm-x")]
    # meets_threshold defaults to True on _candidate() -- the exact shape
    # that triggered the real bug: a true candidate given hedged phrasing
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]

    assert len(llm.calls) == 2  # real retry happened, not silently accepted
    assert "confirmed match" in result.ranked_candidates[0].justification
    assert "more of a stretch" not in result.ranked_candidates[0].justification


def test_rank_candidates_corrects_deterministically_after_two_violations() -> None:
    # both real attempts violate -- the retry alone isn't a guarantee
    # (real LLM behavior can repeat), so the deterministic fallback must
    # still produce a non-contradictory, confident final line
    llm = _FakeLLM(results=[_violating_result(), _violating_result()])
    candidates = [_candidate(0, "alm-x")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]

    assert (
        len(llm.calls) == 2
    )  # never a third call -- correction is deterministic, not another retry
    justification = result.ranked_candidates[0].justification
    assert "more of a stretch" not in justification
    assert "confirmed match" in justification
    assert "Real course line." in justification  # the real grounded content above it is preserved


def test_rank_candidates_corrects_the_shallow_field_too_after_two_violations() -> None:
    # _violating_result's own justification_shallow also contains the
    # banned "more of a stretch" phrasing -- the deterministic correction
    # must fix BOTH fields, not just the deep one, since the shallow field
    # is what a public, unverified response actually shows.
    llm = _FakeLLM(results=[_violating_result(), _violating_result()])
    candidates = [_candidate(0, "alm-x")]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]

    shallow = result.ranked_candidates[0].justification_shallow
    assert "more of a stretch" not in shallow
    assert "confirmed" in shallow.lower()


def test_rank_candidates_does_not_retry_when_meets_threshold_false_hedges() -> None:
    # the exact same hedging phrasing is CORRECT and expected for a false
    # candidate -- must never trigger the violation check
    llm = _FakeLLM(result=_violating_result())
    candidates = [
        CandidateInput(
            index=0,
            alumni_id=None,
            master_university_id="uni-live-greenwich",
            university_name="University of Greenwich",
            meets_threshold=False,
            story="A story.",
            chunks=["chunk text"],
        )
    ]
    result = asyncio.run(rank_candidates(llm, _student(), candidates))  # type: ignore[arg-type]

    assert len(llm.calls) == 1  # no retry -- this phrasing is exactly correct here
    assert "more of a stretch" in result.ranked_candidates[0].justification


def test_violates_confidence_voice_true_only_for_meets_threshold_true() -> None:
    from app.services.matching_ranking import _violates_confidence_voice

    hedged_true = RankedCandidate(
        master_university_id="uni-x",
        university_name="Uni X",
        meets_threshold=True,
        rank=1,
        justification="This is not a clear top pick for you.",
    )
    hedged_false = RankedCandidate(
        master_university_id="uni-x",
        university_name="Uni X",
        meets_threshold=False,
        rank=1,
        justification="This is not a clear top pick for you.",
    )
    confident_true = RankedCandidate(
        master_university_id="uni-x",
        university_name="Uni X",
        meets_threshold=True,
        rank=1,
        justification="This is a confirmed match.",
    )
    assert _violates_confidence_voice(hedged_true) is True
    assert _violates_confidence_voice(hedged_false) is False
    assert _violates_confidence_voice(confident_true) is False


def test_violates_confidence_voice_catches_real_wording_variants() -> None:
    # real E2E finding, same date: the model varies its exact hedging
    # wording between calls -- "This is a stretch for you..." (no "more
    # of a" prefix) slipped past the original exact-phrase-only list and
    # shipped hedged text for a real meets_threshold=true candidate.
    from app.services.matching_ranking import _violates_confidence_voice

    def _true_candidate(justification: str) -> RankedCandidate:
        return RankedCandidate(
            master_university_id="uni-x",
            university_name="Uni X",
            meets_threshold=True,
            rank=1,
            justification=justification,
        )

    assert _violates_confidence_voice(_true_candidate("This is a stretch for you.")) is True
    assert _violates_confidence_voice(_true_candidate("Quite a stretch, honestly.")) is True
    assert (
        _violates_confidence_voice(
            _true_candidate("This candidate is not a confirmed match, but real.")
        )
        is True
    )


def test_correct_confidence_voice_anchors_in_alumni_precedent_when_present() -> None:
    from app.services.matching_ranking import _correct_confidence_voice

    with_alumni = RankedCandidate(
        alumni_id="alm-x",
        source="alumni",
        master_university_id="uni-x",
        university_name="Uni X",
        meets_threshold=True,
        rank=1,
        justification="Real course line.\nThis is more of a stretch than a confirmed match.",
    )
    corrected = _correct_confidence_voice(with_alumni)
    assert "Real course line." in corrected.justification  # real content preserved
    assert "more of a stretch" not in corrected.justification
    assert "real student with a similar background" in corrected.justification

    without_alumni = RankedCandidate(
        alumni_id=None,
        master_university_id="uni-y",
        university_name="Uni Y",
        meets_threshold=True,
        rank=1,
        justification="Real course line.\nThis is more of a stretch than a confirmed match.",
    )
    corrected_no_alumni = _correct_confidence_voice(without_alumni)
    assert "real student with a similar background" not in corrected_no_alumni.justification
    assert "confirmed strong match" in corrected_no_alumni.justification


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
    from app.services.matching_advisor import _ImprovementAdvice

    llm = _FakeLLM(
        result=_ImprovementAdvice(
            opening_message="Hi Tanvir, honest opening.",
            advice="Here's the honest gap and how to close it.",
            closing_advice="Here's the concrete next step.",
        )
    )
    result = asyncio.run(
        generate_improvement_advice(llm, _student(name="Tanvir"), [_near_miss("uni-x")])  # type: ignore[arg-type]
    )
    assert result is not None
    assert result.opening_message == "Hi Tanvir, honest opening."
    assert result.advice == "Here's the honest gap and how to close it."
    assert result.closing_advice == "Here's the concrete next step."


def test_generate_improvement_advice_returns_none_on_any_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # additive, no_match-only field -- a failure here must never break the
    # response the caller already has (the honest NO_MATCH_MESSAGE), unlike
    # rank_candidates' MatchReasoningError-raising contract.
    llm = _FakeLLM(error=ValueError("simulated provider failure"))
    with caplog.at_level(logging.WARNING, logger="app.services.matching_advisor"):
        result = asyncio.run(
            generate_improvement_advice(llm, _student(), [_near_miss("uni-x")])  # type: ignore[arg-type]
        )
    assert result is None
    assert any("improvement-advice call failed" in r.message for r in caplog.records)


def test_advisor_user_prompt_excludes_contact_pii_includes_name() -> None:
    from app.services.matching_advisor import _advisor_user_prompt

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
    from app.services.matching_advisor import _advisor_user_prompt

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
    from app.services.matching_advisor import ADVISOR_SYSTEM_PROMPT

    normalized = " ".join(ADVISOR_SYSTEM_PROMPT.split())
    assert "Never claim or imply a university WILL accept" in normalized
    assert "never a promise of admission" in normalized
    assert "you are NEVER inferring, calculating, or guessing a gap yourself" in normalized
    assert "never mention a gap or a university that isn't in the list given to you" in normalized
    assert "Never write a raw URL" in normalized

    # response-structure split (2026-07-31, round 3): this advisor call is
    # the ONLY narrative content for a true no_match (no ranked_candidates
    # exist), so it needs its own opening/advice/closing split too.
    assert "opening_message" in normalized
    assert "closing_advice" in normalized
    assert "never blend them together" in normalized
