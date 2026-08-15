"""Smoke test: PDF upload (extract-only, deferred chunking) against real
Postgres, plus the upload -> scrape round trip.

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import pdf_sources, scraping

pytestmark = pytest.mark.smoke


def _minimal_pdf(lines: list[str]) -> bytes:
    """Build a tiny valid single-page PDF whose extracted text is the given lines."""

    def escape(line: str) -> str:
        return line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    ops = (
        "BT /F1 12 Tf 14 TL 72 720 Td " + " ".join(f"({escape(ln)}) Tj T*" for ln in lines) + " ET"
    )
    stream = ops.encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (
        len(objects) + 1,
        xref_at,
    )
    return bytes(out)


async def _seed_university(engine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'PDF Upload Smoke University')"
            ),
            {"id": university_id},
        )


async def _cleanup_university(engine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
    await engine.dispose()


async def _upload_then_scrape_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    pdf_bytes = _minimal_pdf(
        [
            "Tuition for the MSc Data Science programme is 15,000 GBP per year.",
            "Applicants need an Upper Second Class Honours degree or equivalent.",
        ]
    )
    try:
        await _seed_university(engine, university_id)

        # 1 & 2 -- upload extracts + stores extracted_text only, real round trip
        saved = await pdf_sources.save_pdf(
            engine, settings, university_id, "prospectus.pdf", pdf_bytes
        )
        assert saved.status == "active"

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT extracted_text FROM university_pdf_sources WHERE pdf_id = :pdf_id"
                    ),
                    {"pdf_id": saved.pdf_id},
                )
            ).one()
        assert "15,000 GBP" in row.extracted_text
        assert "Honours" in row.extracted_text

        # 3 -- deferred chunking: no university_chunks row exists yet, the
        # key behavioral guarantee of this redesign (chunking only ever
        # happens at scrape time, never at upload).
        async with engine.connect() as conn:
            pre_scrape_chunks = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM university_chunks WHERE pdf_id = :pdf_id"),
                    {"pdf_id": saved.pdf_id},
                )
            ).scalar_one()
        assert pre_scrape_chunks == 0

        # 4 -- trigger the real chunk-creation path a scrape uses for this
        # PDF (insert_staging_chunks directly, not the full run_scrape() --
        # this exercises the real chunk_markdown() split + real INSERT,
        # without also re-testing the metadata delta-check LLM call, which
        # is unrelated to what this test is verifying and already covered
        # elsewhere). Chunk tagging is stubbed to skip the real Gemini call.
        async def fake_classify(llm: object, chunk_text: str) -> list[str]:
            return []

        monkeypatch.setattr("app.services.scraping.classify_chunk_programs_or_empty", fake_classify)

        pdf_sources_for_scrape = await scraping.get_pdf_sources_for_scrape(
            engine, university_id, [saved.pdf_id]
        )
        assert len(pdf_sources_for_scrape) == 1
        staged, superseded = await scraping.insert_staging_chunks(
            engine, None, university_id, pdf_sources_for_scrape  # type: ignore[arg-type]
        )
        assert superseded == 0
        assert len(staged) >= 1

        async with engine.connect() as conn:
            post_scrape_chunks = (
                await conn.execute(
                    text(
                        "SELECT chunk_id, pdf_id, status FROM university_chunks "
                        "WHERE pdf_id = :pdf_id"
                    ),
                    {"pdf_id": saved.pdf_id},
                )
            ).all()
        assert len(post_scrape_chunks) == len(staged)
        for chunk in post_scrape_chunks:
            assert chunk.pdf_id == saved.pdf_id
            assert chunk.status == "staging"
    finally:
        await _cleanup_university(engine, university_id)


def test_save_pdf_then_scrape_real_postgres_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_upload_then_scrape_scenario(monkeypatch))
