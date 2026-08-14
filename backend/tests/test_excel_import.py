"""Sprint 9: Excel bootstrap-import pipeline."""

import asyncio
import zipfile
from typing import Any

import pytest

from app.services.excel_import import (
    NARRATIVE_COLUMNS,
    ExcelImportExtraction,
    ImportRowResult,
    build_narrative_content,
    convert_to_gbp,
    extract_row,
    import_one_row,
    validate_identity,
)
from app.services.universities import UniversityRead
from app.services.xlsx_reader import parse_excel_rows

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _col_letter(index: int) -> str:
    letters = ""
    index += 1
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _write_minimal_xlsx(path: str, headers: list[str], rows: list[list[str | None]]) -> None:
    """A minimal-but-real .xlsx: only the two parts parse_excel_rows actually
    reads (sharedStrings.xml, worksheets/sheet1.xml) -- sufficient to test the
    real zipfile+xml.etree parsing path without needing openpyxl/pandas or a
    real Excel file on disk."""
    all_rows = [headers] + rows
    shared: list[str] = []
    shared_index: dict[str, int] = {}

    def string_index(value: str) -> int:
        if value not in shared_index:
            shared_index[value] = len(shared)
            shared.append(value)
        return shared_index[value]

    sheet_rows_xml = []
    for r, row in enumerate(all_rows, start=1):
        cells_xml = []
        for c, value in enumerate(row):
            if value is None:
                continue
            ref = f"{_col_letter(c)}{r}"
            idx = string_index(str(value))
            cells_xml.append(f'<c r="{ref}" t="s"><v>{idx}</v></c>')
        sheet_rows_xml.append(f'<row r="{r}">{"".join(cells_xml)}</row>')

    shared_strings_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<sst xmlns="{_NS}" count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared)
        + "</sst>"
    )
    sheet_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{_NS}"><sheetData>{"".join(sheet_rows_xml)}</sheetData></worksheet>'
    )

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", shared_strings_xml)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)


HEADERS = ["source_slug", "University Name", "Country", "City", "Minimum CGPA"]


def test_parse_excel_rows_reads_real_xlsx_structure(tmp_path) -> None:
    path = tmp_path / "test.xlsx"
    _write_minimal_xlsx(
        str(path),
        HEADERS,
        [
            ["uni-a", "University A", "United Kingdom", "London", "Not available in source data"],
            ["uni-b", "University B", "Australia", "Sydney", "2:2 classification"],
        ],
    )

    rows = parse_excel_rows(str(path))

    assert len(rows) == 2
    assert rows[0] == {
        "source_slug": "uni-a",
        "University Name": "University A",
        "Country": "United Kingdom",
        "City": "London",
        "Minimum CGPA": "Not available in source data",
    }
    assert rows[1]["source_slug"] == "uni-b"
    assert rows[1]["Minimum CGPA"] == "2:2 classification"


def test_parse_excel_rows_handles_missing_trailing_cells(tmp_path) -> None:
    """A row with fewer real cells than the header row (common in real
    spreadsheets -- trailing empty cells are simply omitted) must not crash."""
    path = tmp_path / "test.xlsx"
    _write_minimal_xlsx(str(path), HEADERS, [["uni-a", "University A"]])

    rows = parse_excel_rows(str(path))

    assert rows[0]["source_slug"] == "uni-a"
    assert "Minimum CGPA" not in rows[0]


# ── build_narrative_content ──


def test_narrative_content_excludes_not_available_columns() -> None:
    row = {col: "Not available in source data" for col in NARRATIVE_COLUMNS}
    row["University Name"] = "Real University"
    row["Country"] = "United Kingdom"

    content = build_narrative_content(row)

    assert "Real University" in content
    assert "United Kingdom" in content
    assert "Not available in source data" not in content


def test_narrative_content_empty_when_everything_unavailable() -> None:
    row = {col: "Not available in source data" for col in NARRATIVE_COLUMNS}

    assert build_narrative_content(row) == ""


def test_narrative_content_empty_for_missing_row_values() -> None:
    assert build_narrative_content({}) == ""


# ── convert_to_gbp ──


@pytest.mark.parametrize(
    "amount,currency,expected",
    [
        (100.0, "GBP", 100),
        (100.0, "USD", 79),
        (100.0, "EUR", 86),
        (None, "USD", None),
        (100.0, None, None),
        (100.0, "XYZ", None),  # unknown currency -- never guess a rate
    ],
)
def test_convert_to_gbp(amount: float | None, currency: str | None, expected: int | None) -> None:
    assert convert_to_gbp(amount, currency) == expected


# ── real LLM calls, fake LLM ──


class _FakeLLM:
    model = "fake-model"

    def __init__(self, results: dict[type, Any]) -> None:
        self.results = results
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        return self.results[schema]


def test_validate_identity_flags_a_mismatch() -> None:
    from app.services.excel_import import IdentityValidation

    llm = _FakeLLM(
        {IdentityValidation: IdentityValidation(coherent=False, concern="Name/country mismatch")}
    )
    row = {
        "source_slug": "university-of-hertfordshire",
        "University Name": "University Of Hartford",
    }

    result = asyncio.run(validate_identity(llm, row))

    assert result.coherent is False
    assert result.concern == "Name/country mismatch"
    assert "university-of-hertfordshire" in llm.calls[0]["user"]


def test_extract_row_returns_llm_result() -> None:
    llm = _FakeLLM(
        {
            ExcelImportExtraction: ExcelImportExtraction(
                min_ielts_required=6.5,
                stated_tuition_amount=20000.0,
                stated_tuition_currency="GBP",
            )
        }
    )

    result = asyncio.run(extract_row(llm, {"Minimum CGPA": "Not available in source data"}))

    assert result.min_ielts_required == 6.5
    assert result.stated_tuition_amount == 20000.0
    assert result.stated_tuition_currency == "GBP"


# ── import_one_row orchestration (validate -> skip-or-extract -> create ->
# chunk -> embed -> cutover) ──


def _patch_pipeline(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    async def fake_create_university(engine: object, payload: object) -> UniversityRead:
        calls["create_university_payload"] = payload
        return UniversityRead(
            master_university_id="uni-abc123",
            university_name=payload.university_name,
            country=payload.country,
            city=payload.city,
            data_source=payload.data_source,
            last_updated=__import__("datetime").datetime(2026, 1, 1),
        )

    async def fake_insert_staging_chunks(
        engine, llm, university_id, sources, replace_whole_batch=True
    ):
        calls["insert_sources"] = sources
        calls["insert_university_id"] = university_id
        return [
            __import__("app.services.scraping", fromlist=["StagedChunk"]).StagedChunk(
                chunk_id=1, source_type="excel", data_type=None, raw_chunked_data="content"
            )
        ], 0

    async def fake_upsert_chunk_embeddings(settings, university_id, chunks):
        calls["upserted_university_id"] = university_id
        calls["upserted_chunks"] = chunks

    async def fake_run_cutover(engine, settings, redis, university_id):
        calls["cutover_university_id"] = university_id
        from app.services.cutover import CutoverReport

        return CutoverReport(
            master_university_id=university_id, completeness_passed=True, success=True
        )

    monkeypatch.setattr(
        "app.services.excel_import.universities.create_university", fake_create_university
    )
    monkeypatch.setattr(
        "app.services.excel_import.insert_staging_chunks", fake_insert_staging_chunks
    )
    monkeypatch.setattr(
        "app.services.excel_import.upsert_chunk_embeddings", fake_upsert_chunk_embeddings
    )
    monkeypatch.setattr("app.services.excel_import.cutover.run_cutover", fake_run_cutover)
    return calls


def test_import_one_row_skips_incoherent_identity_without_touching_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.excel_import import IdentityValidation

    calls = _patch_pipeline(monkeypatch)

    async def fake_validate(llm, row):
        return IdentityValidation(coherent=False, concern="wrong country entirely")

    monkeypatch.setattr("app.services.excel_import.validate_identity", fake_validate)

    result = asyncio.run(
        import_one_row(
            engine=object(),
            settings=object(),
            redis=object(),
            llm=object(),
            row={
                "source_slug": "university-of-hertfordshire",
                "University Name": "University Of Hartford",
                "Country": "United States",
            },
        )
    )

    assert result == ImportRowResult(
        source_slug="university-of-hertfordshire",
        outcome="skipped_incoherent",
        concern="wrong country entirely",
    )
    assert "create_university_payload" not in calls  # never reaches the DB


def test_import_one_row_skips_when_no_narrative_content(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.excel_import import IdentityValidation

    calls = _patch_pipeline(monkeypatch)

    async def fake_validate(llm, row):
        return IdentityValidation(coherent=True)

    monkeypatch.setattr("app.services.excel_import.validate_identity", fake_validate)

    row = {col: "Not available in source data" for col in NARRATIVE_COLUMNS}
    row["source_slug"] = "empty-university"

    result = asyncio.run(
        import_one_row(engine=object(), settings=object(), redis=object(), llm=object(), row=row)
    )

    assert result.outcome == "skipped_no_content"
    assert "create_university_payload" not in calls


def test_import_one_row_full_success_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.excel_import import IdentityValidation

    calls = _patch_pipeline(monkeypatch)

    async def fake_validate(llm, row):
        return IdentityValidation(coherent=True)

    async def fake_extract(llm, row):
        return ExcelImportExtraction(
            min_ielts_required=6.5,
            scholarship_available=None,
            stated_tuition_amount=20000.0,
            stated_tuition_currency="GBP",
        )

    monkeypatch.setattr("app.services.excel_import.validate_identity", fake_validate)
    monkeypatch.setattr("app.services.excel_import.extract_row", fake_extract)

    row = {
        "source_slug": "cardiff-metropolitan-university",
        "University Name": "Cardiff Metropolitan University",
        "Country": "United Kingdom",
        "City": "Cardiff",
    }

    result = asyncio.run(
        import_one_row(engine=object(), settings=object(), redis=object(), llm=object(), row=row)
    )

    assert result.outcome == "imported"
    assert result.master_university_id == "uni-abc123"
    assert result.cutover_success is True
    assert result.chunks_created == 1

    payload = calls["create_university_payload"]
    assert payload.university_name == "Cardiff Metropolitan University"
    assert payload.country == "United Kingdom"
    assert payload.city == "Cardiff"
    assert payload.data_source == "excel_import"
    assert payload.min_ielts_required == 6.5
    assert payload.average_tuition_fee_annual_gbp == 20000  # GBP -> GBP, no conversion needed

    assert calls["insert_university_id"] == "uni-abc123"
    sources = calls["insert_sources"]
    assert len(sources) == 1
    assert sources[0].source_type == "excel"
    assert "Cardiff Metropolitan University" in sources[0].content
    assert calls["upserted_university_id"] == "uni-abc123"
    assert calls["cutover_university_id"] == "uni-abc123"


# ── LLMRateLimitError handling: a real fixed daily ceiling (500 RPD) is
# lower than a full 275-row run's 550 real calls -- each real LLM call site
# must degrade this one row, never crash the whole batch. ──


def test_import_one_row_degrades_to_rate_limited_on_validation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm import LLMRateLimitError

    calls = _patch_pipeline(monkeypatch)

    async def fake_validate(llm, row):
        raise LLMRateLimitError("gemini rate limited (429): quota exceeded")

    monkeypatch.setattr("app.services.excel_import.validate_identity", fake_validate)

    result = asyncio.run(
        import_one_row(
            engine=object(),
            settings=object(),
            redis=object(),
            llm=object(),
            row={"source_slug": "some-university"},
        )
    )

    assert result == ImportRowResult(source_slug="some-university", outcome="skipped_rate_limited")
    assert "create_university_payload" not in calls  # never reaches the DB


def test_import_one_row_degrades_to_rate_limited_on_extraction_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.excel_import import IdentityValidation
    from app.services.llm import LLMRateLimitError

    calls = _patch_pipeline(monkeypatch)

    async def fake_validate(llm, row):
        return IdentityValidation(coherent=True)

    async def fake_extract(llm, row):
        raise LLMRateLimitError("gemini rate limited (429): quota exceeded")

    monkeypatch.setattr("app.services.excel_import.validate_identity", fake_validate)
    monkeypatch.setattr("app.services.excel_import.extract_row", fake_extract)

    row = {"source_slug": "some-university", "University Name": "Some University"}

    result = asyncio.run(
        import_one_row(engine=object(), settings=object(), redis=object(), llm=object(), row=row)
    )

    assert result == ImportRowResult(source_slug="some-university", outcome="skipped_rate_limited")
    # identity was coherent and narrative was real -- got past both earlier
    # checks, only the extraction call itself was rate-limited
    assert "create_university_payload" not in calls  # never reaches the DB despite that


def test_skipped_rate_limited_is_not_a_settled_outcome() -> None:
    """A future re-run must retry a rate-limited row -- confirmed via the
    same SETTLED_OUTCOMES set scripts/import_excel_universities.py uses to
    decide what to skip."""
    from app.services.excel_import import SETTLED_OUTCOMES

    assert "skipped_rate_limited" not in SETTLED_OUTCOMES
    assert SETTLED_OUTCOMES == {
        "imported",
        "skipped_incoherent",
        "skipped_no_content",
        "skipped_missing_country",
    }
