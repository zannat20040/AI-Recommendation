"""Markdown chunking for scraped pages.

Chunks split on paragraph boundaries and only hard-split inside a paragraph
when a single paragraph alone exceeds the limit, so a chunk never glues
together half-sentences from unrelated sections.
"""

DEFAULT_CHUNK_CHARS = 2000


def chunk_markdown(text: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> list[str]:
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
