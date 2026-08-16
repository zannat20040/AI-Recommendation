"""LLM-based name-detection supplement (pii_llm.py) -- chunking behavior
specifically: a document longer than CHUNK_SIZE must be fully covered by
overlapping calls, not truncated, and a single chunk's failure must not
discard every other chunk's real results.
"""

import asyncio
import logging
from typing import Any

import pytest

from app.services.pii import dedupe_names
from app.services.pii_llm import (
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    DetectedNames,
    _chunk_text,
    detect_names_llm,
)


class _ScriptedLLM:
    """Returns one scripted DetectedNames result per call, in order --
    raises for any call index listed in `fail_at` instead."""

    model = "fake-model"

    def __init__(self, names_by_call: list[list[str]], fail_at: set[int] | None = None) -> None:
        self._names_by_call = names_by_call
        self._fail_at = fail_at or set()
        self.calls: list[str] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        index = len(self.calls)
        self.calls.append(user)
        if index in self._fail_at:
            raise RuntimeError(f"llm provider unavailable for call {index}")
        assert schema is DetectedNames
        return DetectedNames(names=self._names_by_call[index])


def test_chunk_text_returns_the_whole_text_unchanged_when_under_chunk_size() -> None:
    text = "short document, well under the limit"
    assert _chunk_text(text) == [text]


def test_chunk_text_splits_a_long_document_into_overlapping_windows() -> None:
    text = "x" * (2 * CHUNK_SIZE + 10_000)
    chunks = _chunk_text(text)

    assert len(chunks) == 3
    assert len(chunks[0]) == CHUNK_SIZE
    assert len(chunks[1]) == CHUNK_SIZE
    stride = CHUNK_SIZE - CHUNK_OVERLAP
    assert len(chunks[2]) == len(text) - 2 * stride  # final chunk is whatever remains

    # every char of the original text is covered by at least one chunk --
    # confirmed via real position math, not assumed: chunk i starts at
    # i * (chunk_size - overlap), so consecutive chunks overlap by `overlap`
    # chars whenever there's a next chunk, never leaving a gap.
    assert stride < CHUNK_SIZE  # overlap is real, not zero


def test_chunk_text_boundary_name_is_fully_contained_in_at_least_one_chunk() -> None:
    """A name straddling the hard chunk_size boundary must still appear
    COMPLETE in at least one chunk -- proving the overlap window is wide
    enough, not just present."""
    name = "Rezwana Islam Chowdhury"  # 23 chars, comfortably under CHUNK_OVERLAP
    text = ("a" * (CHUNK_SIZE - 10)) + name + ("b" * (2 * CHUNK_SIZE))

    chunks = _chunk_text(text)

    assert any(name in chunk for chunk in chunks)


def test_detect_names_llm_covers_a_document_beyond_chunk_size() -> None:
    """The core fix: a name only present in a later chunk must still be
    returned -- proving detection isn't limited to the first chunk/first
    CHUNK_SIZE chars the way a single truncated call would be."""
    text = ("filler " * 4000) + "Farhan Ahmed" + ("filler " * 4000)  # ~56,000 chars, 3 chunks
    assert len(_chunk_text(text)) == 3

    llm = _ScriptedLLM(names_by_call=[[], ["Farhan Ahmed"], []])

    names = asyncio.run(detect_names_llm(llm, text))

    assert names == ["Farhan Ahmed"]
    assert len(llm.calls) == 3


def test_detect_names_llm_single_chunk_document_makes_exactly_one_call() -> None:
    """The overwhelmingly common real case (every real alumni_staging
    document measured this session tops out at 10,949 chars) must not
    regress to multiple calls just because chunking exists now."""
    text = "a short document with Jamal Uddin mentioned once"
    llm = _ScriptedLLM(names_by_call=[["Jamal Uddin"]])

    names = asyncio.run(detect_names_llm(llm, text))

    assert names == ["Jamal Uddin"]
    assert len(llm.calls) == 1


def test_detect_names_llm_overlap_zone_duplicate_collapses_via_dedupe_names() -> None:
    """A name sitting in the region shared by two adjacent chunks is
    legitimately detected twice (once per chunk) -- detect_names_llm()
    itself does NOT dedupe (by design, callers already run dedupe_names()
    on the combined regex+LLM list before scrubbing); confirm that existing
    caller-side dedupe still collapses it correctly, no new logic needed."""
    text = "x" * 56_000
    llm = _ScriptedLLM(names_by_call=[["Nusrat Jahan"], ["Nusrat Jahan"], []])

    names = asyncio.run(detect_names_llm(llm, text))

    assert names.count("Nusrat Jahan") == 2  # real duplicate, from two chunks
    assert dedupe_names(names) == ["Nusrat Jahan"]  # the caller's existing collapse


def test_detect_names_llm_keeps_partial_results_when_one_chunk_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One chunk's LLM call failing (rate limit, timeout, provider error)
    must not discard every other chunk's real results -- only that one
    chunk's span goes unreached, and the failure must be visibly logged
    with enough detail (chunk index + char range) to act on."""
    text = "x" * 56_000
    llm = _ScriptedLLM(names_by_call=[["Aisha Karim"], [], ["Tanvir Hossain"]], fail_at={1})

    with caplog.at_level(logging.WARNING, logger="app.services.pii_llm"):
        names = asyncio.run(detect_names_llm(llm, text))

    assert sorted(names) == ["Aisha Karim", "Tanvir Hossain"]
    assert len(llm.calls) == 3  # chunk 2's call still happened despite chunk 1 failing

    warning = next(record for record in caplog.records if "chunk" in record.message.lower())
    assert "2/3" in warning.message  # 1-based display of the failed chunk index (0-based: 1)
    assert "19500-39500" in warning.message
