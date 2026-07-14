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


def chunk_markdown(text: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> list[str]:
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
    return chunks
