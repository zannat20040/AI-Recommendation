"""Sprint 8 Part B: per-chunk program classification."""

import asyncio
from typing import Any

import pytest

from app.services.chunk_tagging import (
    MAX_CHUNK_TAGGING_CHARS,
    ChunkProgramTags,
    classify_chunk_programs,
    classify_chunk_programs_or_empty,
)
from app.services.llm import LLMOutputError, LLMRateLimitError


class _FakeLLM:
    model = "fake-model"

    def __init__(self, result: ChunkProgramTags | None = None, raises: Exception | None = None):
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
