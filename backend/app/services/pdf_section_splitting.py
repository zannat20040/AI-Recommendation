"""Raw PDF bytes -> text extraction.

Chunking is deferred to scrape time (app.services.chunking.chunk_markdown,
called from app.services.scraping) -- this module only extracts text;
there is no heading detection or section splitting here anymore.
"""

import io


class PdfExtractionError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"could not extract text from PDF: {detail}")


def extract_pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # deferred: pypdf import is measurably slow

    try:
        reader = PdfReader(io.BytesIO(data))
        # Some embedded/subset fonts (seen in real-world non-Latin-script PDFs,
        # e.g. Bengali conjuncts) make pypdf emit stray NUL bytes mid-word --
        # Postgres TEXT columns reject those outright (asyncpg
        # CharacterNotInRepertoireError), so strip here once for every caller
        # rather than at each DB-writing call site.
        pages = [(page.extract_text() or "").replace("\x00", "") for page in reader.pages]
    except Exception as exc:
        raise PdfExtractionError(str(exc)) from exc
    return "\n\n".join(page for page in pages if page.strip())
