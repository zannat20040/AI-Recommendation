"""Section splitting, heading detection, and PDF text extraction."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import pdf_sections, pdf_sources
from app.services.data_tagging import suggest_data_type_for_text
from app.services.pdf_section_splitting import _is_heading, extract_pdf_text, split_sections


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


# ── heading detection ────────────────────────────────────────


def test_numbered_lines_are_headings() -> None:
    assert _is_heading("3.1 Entry Requirements")
    assert _is_heading("2) Tuition and Fees")


def test_all_caps_lines_are_headings() -> None:
    assert _is_heading("TUITION FEES 2026")


def test_short_title_case_lines_are_headings() -> None:
    assert _is_heading("Accommodation and Living Costs")
    assert _is_heading("Entry Requirements for International Students")


def test_sentences_are_not_headings() -> None:
    assert not _is_heading("The annual tuition fee is 15,000 GBP.")
    assert not _is_heading("Applicants must hold a bachelor degree in a related field")
    assert not _is_heading("")
    assert not _is_heading("£9,250")  # no letters
    assert not _is_heading("X" * 81)  # too long


# ── section splitting ────────────────────────────────────────

SAMPLE = """University of Example prospectus, 2026 edition.

TUITION FEES
Undergraduate courses cost 15,000 GBP per year.
Postgraduate courses cost 17,500 GBP per year.

3.1 Entry Requirements
Applicants need IELTS 6.5 overall.

ACCOMMODATION
Halls of residence cost 6,000 GBP per year.
"""


def test_split_creates_preamble_and_heading_sections() -> None:
    sections = split_sections(SAMPLE)

    assert [s.heading for s in sections] == [
        None,
        "TUITION FEES",
        "3.1 Entry Requirements",
        "ACCOMMODATION",
    ]
    assert [s.section_index for s in sections] == [0, 1, 2, 3]
    assert "prospectus" in sections[0].content
    assert "15,000 GBP" in sections[1].content
    assert "IELTS 6.5" in sections[2].content
    assert "6,000 GBP" in sections[3].content


def test_split_without_headings_yields_single_preamble() -> None:
    sections = split_sections("just one paragraph of plain text with no headings at all.")

    assert len(sections) == 1
    assert sections[0].heading is None
    assert sections[0].section_index == 0


def test_split_empty_text_yields_no_sections() -> None:
    assert split_sections("") == []
    assert split_sections("\n\n   \n") == []


def test_split_drops_bodyless_headings() -> None:
    # a cover-page heading directly followed by another heading has no body to select
    sections = split_sections("UNIVERSITY OF EXAMPLE\nTUITION FEES\n15,000 GBP per year")

    assert [s.heading for s in sections] == ["TUITION FEES"]
    assert sections[0].section_index == 0


# ── data_type tagging for text ───────────────────────────────


def test_text_tagging_follows_schema_rule_precedence() -> None:
    assert suggest_data_type_for_text("TUITION FEES") == "tuition_fees"
    assert suggest_data_type_for_text("Accommodation Options") == "accommodation"
    assert suggest_data_type_for_text("Entry-Requirements") == "admission_criteria"
    # PDF headings space what URLs hyphenate (live Greenfield demo, 2026-07-17)
    assert suggest_data_type_for_text("3.1 Entry Requirements") == "admission_criteria"
    # specific categories win over the generic admission_criteria
    assert suggest_data_type_for_text("Admissions Fees") == "tuition_fees"
    assert suggest_data_type_for_text("Campus Life") is None


# ── PDF text extraction ──────────────────────────────────────


def test_extract_pdf_text_reads_lines_from_a_real_pdf() -> None:
    pdf = _minimal_pdf(["TUITION FEES", "Undergraduate courses cost 15,000 GBP per year."])

    text = extract_pdf_text(pdf)

    assert "TUITION FEES" in text
    assert "15,000 GBP" in text


def test_extracted_pdf_splits_into_sections() -> None:
    pdf = _minimal_pdf(
        [
            "TUITION FEES",
            "Undergraduate courses cost 15,000 GBP per year.",
            "ACCOMMODATION",
            "Halls cost 6,000 GBP per year.",
        ]
    )

    sections = split_sections(extract_pdf_text(pdf))

    assert [s.heading for s in sections] == ["TUITION FEES", "ACCOMMODATION"]


# ── extract-then-discard upload, real Postgres -- no file ever touches disk ──


@pytest.mark.smoke
def test_save_pdf_extracts_and_discards_real_postgres_round_trip() -> None:
    asyncio.run(_save_pdf_extract_then_discard_scenario())


async def _save_pdf_extract_then_discard_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    university_id = f"uni-smoke-{uuid4().hex[:8]}"
    pdf_bytes = _minimal_pdf(
        [
            "TUITION FEES",
            "Undergraduate courses cost 15,000 GBP per year.",
            "ACCOMMODATION",
            "Halls cost 6,000 GBP per year.",
        ]
    )
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO university_metadata (master_university_id, university_name) "
                    "VALUES (:id, 'PDF Extract Smoke University')"
                ),
                {"id": university_id},
            )

        saved = await pdf_sources.save_pdf(
            engine, settings, university_id, "prospectus.pdf", pdf_bytes
        )

        assert saved.status == "active"
        assert not hasattr(saved, "storage_path")

        # candidate_sections was persisted with the real split -- confirmed by
        # reading it straight back out of Postgres, not just trusting the
        # return value.
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT candidate_sections FROM university_pdf_sources "
                        "WHERE pdf_id = :pdf_id"
                    ),
                    {"pdf_id": saved.pdf_id},
                )
            ).one()
        headings = [s["heading"] for s in row.candidate_sections]
        assert headings == ["TUITION FEES", "ACCOMMODATION"]

        # no file was ever written anywhere under pdf_storage_dir for this upload
        storage_root = Path(settings.pdf_storage_dir)
        written_files = (
            list(storage_root.glob(f"*{saved.pdf_id}*")) if storage_root.exists() else []
        )
        assert written_files == []

        # Review Sections reads the persisted split back, matching save_pdf's own
        candidates = await pdf_sections.list_section_candidates(engine, university_id, saved.pdf_id)
        assert [c.heading for c in candidates] == ["TUITION FEES", "ACCOMMODATION"]
        assert candidates[0].suggested_data_type == "tuition_fees"
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM university_metadata WHERE master_university_id = :id"),
                {"id": university_id},
            )
        await engine.dispose()
