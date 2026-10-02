"""Sprint 8 Part B: per-chunk program classification."""

import asyncio
from typing import Any

import pytest

from app.services.chunk_tagging import (
    MAX_CHUNK_TAGGING_CHARS,
    ChunkProgramTags,
    ChunkProgramTagsBatch,
    classify_chunk_programs,
    classify_chunk_programs_batch,
    classify_chunk_programs_or_empty,
)
from app.services.llm import LLMOutputError, LLMRateLimitError


class _FakeLLM:
    model = "fake-model"

    def __init__(self, result: Any | None = None, raises: Exception | None = None):
        self.result = result
        self.raises = raises
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if self.raises is not None:
            raise self.raises
        assert self.result is not None
        return self.result


def test_classify_chunk_programs_returns_llm_result() -> None:
    llm = _FakeLLM(result=ChunkProgramTags(detected_program_tags=["MSc Data Science"]))

    result = asyncio.run(classify_chunk_programs(llm, "Entry requirements for MSc Data Science."))

    assert result.detected_program_tags == ["MSc Data Science"]
    assert llm.calls[0]["schema"] is ChunkProgramTags


def test_classify_chunk_programs_truncates_long_chunk_text() -> None:
    llm = _FakeLLM(result=ChunkProgramTags())
    long_text = "x" * (MAX_CHUNK_TAGGING_CHARS + 500)

    asyncio.run(classify_chunk_programs(llm, long_text))

    assert len(llm.calls[0]["user"]) == MAX_CHUNK_TAGGING_CHARS


def test_empty_tag_list_is_a_valid_result_not_an_error() -> None:
    llm = _FakeLLM(result=ChunkProgramTags(detected_program_tags=[]))

    result = asyncio.run(
        classify_chunk_programs(llm, "How to apply: submit your application online.")
    )

    assert result.detected_program_tags == []


@pytest.mark.parametrize(
    "exc",
    [
        LLMRateLimitError("gemini rate limited (429): quota exceeded"),
        LLMOutputError("gemini returned no parsed ChunkProgramTags output"),
    ],
)
def test_classify_chunk_programs_or_empty_degrades_to_empty_on_known_failures(
    exc: Exception,
) -> None:
    llm = _FakeLLM(raises=exc)

    result = asyncio.run(classify_chunk_programs_or_empty(llm, "some chunk text"))

    assert result == []


def test_classify_chunk_programs_or_empty_propagates_unexpected_errors() -> None:
    """Only the two known/transient failure modes fail open -- anything else
    (a real bug) must still surface, not be silently swallowed as 'untagged'."""
    llm = _FakeLLM(raises=ValueError("something genuinely broken"))

    with pytest.raises(ValueError):
        asyncio.run(classify_chunk_programs_or_empty(llm, "some chunk text"))


# ── classify_chunk_programs_batch (2026-10, scrape-speed fix) ──────────────


def test_classify_chunk_programs_batch_empty_input_makes_no_call() -> None:
    llm = _FakeLLM()

    result = asyncio.run(classify_chunk_programs_batch(llm, []))

    assert result == []
    assert llm.calls == []


def test_classify_chunk_programs_batch_single_chunk_uses_the_single_chunk_path() -> None:
    """One chunk should still go through the plain single-result schema, not
    the batch one -- no reason to pay the batch prompt's overhead for one."""
    llm = _FakeLLM(result=ChunkProgramTags(detected_program_tags=["MBA"]))

    result = asyncio.run(classify_chunk_programs_batch(llm, ["chunk about the MBA"]))

    assert result == [["MBA"]]
    assert llm.calls[0]["schema"] is ChunkProgramTags


def test_classify_chunk_programs_batch_returns_tags_in_input_order() -> None:
    llm = _FakeLLM(
        result=ChunkProgramTagsBatch(
            results=[
                ChunkProgramTags(detected_program_tags=["MSc Finance"]),
                ChunkProgramTags(detected_program_tags=[]),
                ChunkProgramTags(detected_program_tags=["MSc Data Science", "MBA"]),
            ]
        )
    )

    result = asyncio.run(
        classify_chunk_programs_batch(llm, ["finance chunk", "general chunk", "mixed chunk"])
    )

    assert result == [["MSc Finance"], [], ["MSc Data Science", "MBA"]]
    assert llm.calls[0]["schema"] is ChunkProgramTagsBatch
    # every chunk's text actually reached the prompt, under its own marker
    assert "--- CHUNK 1 OF 3 ---" in llm.calls[0]["user"]
    assert "finance chunk" in llm.calls[0]["user"]
    assert "--- CHUNK 3 OF 3 ---" in llm.calls[0]["user"]
    assert "mixed chunk" in llm.calls[0]["user"]


@pytest.mark.parametrize(
    "exc",
    [
        LLMRateLimitError("gemini rate limited (429): quota exceeded"),
        LLMOutputError("gemini returned no parsed ChunkProgramTagsBatch output"),
    ],
)
def test_classify_chunk_programs_batch_degrades_whole_batch_to_empty_on_known_failures(
    exc: Exception,
) -> None:
    llm = _FakeLLM(raises=exc)

    result = asyncio.run(classify_chunk_programs_batch(llm, ["chunk a", "chunk b", "chunk c"]))

    assert result == [[], [], []]


def test_classify_chunk_programs_batch_propagates_unexpected_errors() -> None:
    llm = _FakeLLM(raises=ValueError("something genuinely broken"))

    with pytest.raises(ValueError):
        asyncio.run(classify_chunk_programs_batch(llm, ["chunk a", "chunk b"]))


def test_classify_chunk_programs_batch_falls_back_per_chunk_on_count_mismatch() -> None:
    """If the model returns the wrong number of results, trusting positional
    order would silently misalign tags to the wrong chunk -- the real risk
    batching introduces. Falling back to one call per chunk in THIS batch is
    the only way to be sure which result belongs to which chunk once the
    count itself can't be trusted."""

    class _MismatchThenFixedLLM:
        model = "fake-model"

        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
            self.calls.append({"system": system, "user": user, "schema": schema})
            if schema is ChunkProgramTagsBatch:
                # only 1 result for 2 chunks -- a real miscount
                return ChunkProgramTagsBatch(
                    results=[ChunkProgramTags(detected_program_tags=["MBA"])]
                )
            assert schema is ChunkProgramTags
            return ChunkProgramTags(detected_program_tags=["recovered"])

    llm = _MismatchThenFixedLLM()

    result = asyncio.run(classify_chunk_programs_batch(llm, ["chunk a", "chunk b"]))

    assert result == [["recovered"], ["recovered"]]
    # 1 batch attempt + 2 individual fallback calls
    assert len(llm.calls) == 3
