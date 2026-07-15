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
    text: str, max_chars: int = DEFAULT_CHUNK_CHARS, min_chars: int = MIN_CHUNK_CHARS
) -> list[str]:
    text = strip_link_targets(text)
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        pieces = (
            [paragraph[i : i + max_chars] for i in range(0, len(paragraph), max_chars)]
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
