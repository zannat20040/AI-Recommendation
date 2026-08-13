"""Markdown chunking for scraped pages.

Chunks split on paragraph boundaries and only hard-split inside a paragraph
when a single paragraph alone exceeds the limit, so a chunk never glues
together half-sentences from unrelated sections.

Link targets are stripped before chunking: scraped pages (e.g. course-module
lists) carry huge base64/AJAX URLs that made some chunks ~80% noise, wasting
embedding quality. Only the visible link text is kept.
"""

import re

DEFAULT_CHUNK_CHARS = 2000
# a chunk below this merges into its neighbor (or is dropped when it has none):
# a 5-character "Apply" fragment is pure noise as a standalone embedding
MIN_CHUNK_CHARS = 20
# How far past max_chars a hard paragraph-split may look for a real sentence
# end before giving up and cutting exactly at max_chars anyway -- bounded so
# one missing period nearby (e.g. inside a long run-on table/list) can't grow
# a single chunk unreasonably large.
MAX_SENTENCE_EXTENSION = 250

# Real sentence end: . ! or ? optionally followed by a closing quote/paren,
# then whitespace or end-of-string. Deliberately NOT colons/semicolons --
# those mark a mid-sentence pause, not an actual sentence boundary, so
# extending to one wouldn't avoid a cut-off thought the way this fix intends.
_SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s|$)")

# inline links/images: [text](target "title") / ![alt](target) -> text / alt.
# The target may contain one level of balanced parentheses (common in URLs).
_INLINE_LINK = re.compile(r"!?\[([^\]]*)\]\([^()]*(?:\([^()]*\)[^()]*)*\)")
# autolinks like <https://example.com/page>
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
# reference-style definitions on their own line: [1]: https://example.com
_REFERENCE_DEF = re.compile(r"^\s*\[[^\]]+\]:\s+\S+.*$", re.MULTILINE)


def strip_link_targets(markdown: str) -> str:
    """Drop URL targets from markdown, keeping only human-visible text."""
    stripped = _INLINE_LINK.sub(lambda m: m.group(1), markdown)
    stripped = _AUTOLINK.sub(lambda m: m.group(1), stripped)
    return _REFERENCE_DEF.sub("", stripped)


def _split_long_paragraph(paragraph: str, max_chars: int, max_extension: int) -> list[str]:
    """Hard-split a paragraph too long for one chunk, extending each cut
    forward to the nearest real sentence end within max_extension chars
    past max_chars -- rather than a raw character-count slice that can (and
    real-world does, see chunking.py's own tests) land mid-sentence.

    Falls back to a plain cut at max_chars when no sentence end appears in
    that window (e.g. a long pipe-delimited table row) -- there's nothing
    sentence-like to extend to in that content anyway.
    """
    pieces: list[str] = []
    start = 0
    n = len(paragraph)
    while n - start > max_chars:
        limit = start + max_chars
        window_end = min(limit + max_extension, n)
        match = _SENTENCE_END.search(paragraph, limit, window_end)
        cut = match.end() if match else limit
        pieces.append(paragraph[start:cut].strip())
        start = cut
    pieces.append(paragraph[start:].strip())
    return [p for p in pieces if p]


def _merge_short_chunks(chunks: list[str], min_chars: int) -> list[str]:
    """Fold any chunk under min_chars into its neighbor; drop it when it has none.

    Merging may push a chunk slightly over max_chars — acceptable, the
    embedding model truncates at token level anyway.
    """
    merged: list[str] = []
    for chunk in chunks:
        if merged and (len(chunk) < min_chars or len(merged[-1]) < min_chars):
            merged[-1] = f"{merged[-1]}\n\n{chunk}"
        else:
            merged.append(chunk)
    return [chunk for chunk in merged if len(chunk) >= min_chars]


def chunk_markdown(
    text: str,
    max_chars: int = DEFAULT_CHUNK_CHARS,
    min_chars: int = MIN_CHUNK_CHARS,
    max_extension: int = MAX_SENTENCE_EXTENSION,
) -> list[str]:
    text = strip_link_targets(text)
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        pieces = (
            _split_long_paragraph(paragraph, max_chars, max_extension)
            if len(paragraph) > max_chars
            else [paragraph]
        )
        for piece in pieces:
            if current and len(current) + len(piece) + 2 > max_chars:
                chunks.append(current)
                current = piece
            else:
                current = f"{current}\n\n{piece}" if current else piece
    if current:
        chunks.append(current)
    return _merge_short_chunks(chunks, min_chars)
