"""Tests for the bulk course-entry CSV import feature
(app/services/course_entry_import.py + app/api/routes/course_entry_import.py).

Organized in four layers, cheapest/most-isolated first:
  1. Pure row-level logic (normalize_degree_level, truncate, build_fields, ...)
     -- no DB/Redis/network involved.
  2. CSV parsing/grouping.
  3. Session/mapping/validate/commit against a FakeRedis (session/commit-status
     only) + monkeypatched course_entries service calls. University mapping
     is now persistent in Postgres (course_import_university_mapping), not
     Redis, so get_mapping/update_mapping tests use a REAL engine against
     the real dev DB -- cleaned up (_cleanup_mapping) after every test that
     writes to it, same pattern as this session's other live-DB smoke tests.
  4. Route tests, service layer mocked -- same style as test_course_entries.py.

No pytest-asyncio in this project (see test_alumni.py's own service-layer
tests) -- async logic is driven via asyncio.run(...) inside a plain sync
test function, not native `async def test_...`.
"""

import asyncio
import csv
import io
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.main import app
from app.services import course_entry_import as import_service
from app.services import course_import_lock
from app.services.course_entries import CourseEntry, CourseEntryFields
from tests.conftest import ADMIN_AUTH_HEADERS


def _real_engine() -> AsyncEngine:
    return create_async_engine(get_settings().database_url, pool_pre_ping=True)


@pytest.fixture(scope="module", autouse=True)
def _two_universities():
    """Some tests below pick existing universities; a new database has none."""
    fake_ids = ["uni-import-test-1", "uni-import-test-2"]

    async def _run(statement: str, only_if_missing: bool) -> bool:
        engine = _real_engine()
        async with engine.begin() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM university_metadata"))).scalar()
            needed = not only_if_missing or count < 2
            if needed:
                for university_id in fake_ids:
                    await conn.execute(text(statement), {"id": university_id})
        await engine.dispose()
        return needed

    added = asyncio.run(
        _run(
            "INSERT INTO university_metadata (master_university_id, university_name) "
            "VALUES (:id, :id) ON CONFLICT DO NOTHING",
            True,
        )
    )
    yield
    if added:
        asyncio.run(_run("DELETE FROM university_metadata WHERE master_university_id = :id", False))


async def _cleanup_mapping(engine: AsyncEngine, *source_keys: str) -> None:
    async with engine.begin() as conn:
        for key in source_keys:
            await conn.execute(
                text("DELETE FROM course_import_university_mapping WHERE source_key = :key"),
                {"key": key},
            )


# ---------------------------------------------------------------------------
# Layer 1: pure row-level logic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Postgraduate", "Postgraduate"),
        ("post graduate", "Postgraduate"),
        ("Post-graduate", "Postgraduate"),
        ("Post Graduation", "Postgraduate"),
        ("  PHD  ", "PhD"),
        ("undergraduate", "Undergraduate"),
        ("Foundation (Pathway)", "Foundation (Pathway)"),
    ],
)
def test_normalize_degree_level_recognizes_known_variants(raw: str, expected: str) -> None:
    normalized, recognized = import_service.normalize_degree_level(raw)
    assert normalized == expected
    assert recognized is True


def test_normalize_degree_level_passes_through_unknown_value_unrecognized() -> None:
    normalized, recognized = import_service.normalize_degree_level("Business and Management")
    assert normalized == "Business and Management"
    assert recognized is False


def test_dedup_key_normalizes_whitespace_and_case() -> None:
    a = import_service.dedup_key("  MBA   Business ", "Postgraduate")
    b = import_service.dedup_key("mba business", "postgraduate")
    assert a == b


def test_split_list_handles_commas_semicolons_and_blank() -> None:
    assert import_service.split_list("Passport; Transcript, Reference letter") == [
        "Passport",
        "Transcript",
        "Reference letter",
    ]
    assert import_service.split_list("") == []
    assert import_service.split_list("   ") == []


def test_truncate_leaves_short_values_unflagged() -> None:
    flags: list[str] = []
    result = import_service.truncate("short text", 100, "field", flags)
    assert result == "short text"
    assert flags == []


def test_truncate_cuts_long_values_and_flags() -> None:
    flags: list[str] = []
    value = "x" * 1500
    result = import_service.truncate(value, 1000, "academic", flags)
    assert len(result) == 1000
    assert flags == ["truncated_academic:1500->1000"]


def test_scholarship_amount_text_appends_currency_when_present() -> None:
    row = {"Scholarship Amount": "5000", "Currency": "MYR"}
    assert import_service.scholarship_amount_text(row) == "5000 MYR"


def test_scholarship_amount_text_bare_when_no_currency() -> None:
    row = {"Scholarship Amount": "5000", "Currency": ""}
    assert import_service.scholarship_amount_text(row) == "5000"


class _FakeAsyncClient:
    """Stands in for httpx.AsyncClient in tests -- returns canned responses
    per-URL instead of making a real network call."""

    def __init__(self, responses: dict[str, httpx.Response]) -> None:
        self.responses = responses

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return self.responses[url]


FRANKFURTER_URL = "https://api.frankfurter.app/latest"


def test_get_gbp_rate_uses_frankfurter_when_available() -> None:
    async def _run() -> None:
        client = _FakeAsyncClient(
            {FRANKFURTER_URL: httpx.Response(200, json={"rates": {"GBP": 0.75}})}
        )
        cache: dict[str, float] = {}
        rate = await import_service.get_gbp_rate(client, "USD", cache)
        assert rate == 0.75
        assert cache == {"USD": 0.75}

    asyncio.run(_run())


def test_get_gbp_rate_falls_back_to_open_er_api(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_frankfurter(client, currency):
        return None

    async def fake_open_er(client, currency):
        assert currency == "AED"
        return 0.202

    monkeypatch.setattr(import_service, "_frankfurter_rate", fake_frankfurter)
    monkeypatch.setattr(import_service, "_open_er_api_rate", fake_open_er)

    async def _run() -> None:
        cache: dict[str, float] = {}
        rate = await import_service.get_gbp_rate(None, "AED", cache)
        assert rate == 0.202

    asyncio.run(_run())


def test_get_gbp_rate_raises_when_both_sources_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_none(client, currency):
        return None

    monkeypatch.setattr(import_service, "_frankfurter_rate", fake_none)
    monkeypatch.setattr(import_service, "_open_er_api_rate", fake_none)

    async def _run() -> None:
        with pytest.raises(ValueError, match="no FX rate available"):
            await import_service.get_gbp_rate(None, "XYZ", {})

    asyncio.run(_run())


def test_get_gbp_rate_is_cached_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    call_count = 0

    async def fake_frankfurter(client, currency):
        nonlocal call_count
        call_count += 1
        return 0.8

    monkeypatch.setattr(import_service, "_frankfurter_rate", fake_frankfurter)

    async def _run() -> None:
        cache: dict[str, float] = {}
        await import_service.get_gbp_rate(None, "EUR", cache)
        await import_service.get_gbp_rate(None, "EUR", cache)

    asyncio.run(_run())
    assert call_count == 1


def test_to_gbp_amount_gbp_passthrough_no_conversion() -> None:
    async def _run() -> None:
        result = await import_service.to_gbp_amount(None, "12450", "GBP", {})
        assert result == 12450

    asyncio.run(_run())


def test_to_gbp_amount_blank_returns_none() -> None:
    async def _run() -> None:
        assert await import_service.to_gbp_amount(None, "", "GBP", {}) is None

    asyncio.run(_run())


def test_to_gbp_amount_non_numeric_returns_none() -> None:
    async def _run() -> None:
        assert await import_service.to_gbp_amount(None, "N/A", "GBP", {}) is None

    asyncio.run(_run())


def test_to_gbp_amount_converts_non_gbp_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rate(client, currency, cache):
        assert currency == "USD"
        return 0.75

    monkeypatch.setattr(import_service, "get_gbp_rate", fake_rate)

    async def _run() -> None:
        result = await import_service.to_gbp_amount(None, "1000", "USD", {})
        assert result == 750

    asyncio.run(_run())


def _base_row(**overrides: str) -> dict:
    row = {
        "Course Name": "MBA",
        "Degree Level": "Postgraduate",
        "Duration": "1 year",
        "Intakes": "January 2027",
        "Study Mode": "Full-time",
        "Campus": "Main Campus",
        "Programme Period": "",
        "Academic Requirement": "2:2 or above",
        "English Test Type": "IELTS",
        "English Min Score": "6.5",
        "English Notes": "",
        "Country-Specific Requirements": "",
        "Required Documents": "",
        "Additional Requirements": "",
        "Annual Tuition": "12000",
        "Currency": "GBP",
        "Deposit Amount": "",
        "Deposit Notes": "",
        "Scholarship Name": "",
        "Scholarship Eligibility": "",
        "Scholarship Amount": "",
        "University Accommodation": "",
        "Private Accommodation": "",
        "University": "Test University",
        "Country": "United Kingdom",
    }
    row.update(overrides)
    return row


def test_build_fields_empty_course_name_raises_row_skipped() -> None:
    row = _base_row(**{"Course Name": ""})

    async def _run() -> None:
        with pytest.raises(import_service.RowSkipped) as exc_info:
            await import_service.build_fields(row, [], None, {})
        assert exc_info.value.reason == "empty_course_name"

    asyncio.run(_run())


def test_build_fields_empty_degree_level_raises_row_skipped() -> None:
    row = _base_row(**{"Degree Level": ""})

    async def _run() -> None:
        with pytest.raises(import_service.RowSkipped) as exc_info:
            await import_service.build_fields(row, [], None, {})
        assert exc_info.value.reason == "empty_degree_level"

    asyncio.run(_run())


def test_build_fields_flags_unrecognized_degree_level() -> None:
    row = _base_row(**{"Degree Level": "Business and Management"})

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert fields.course_details.degree_level == "Business and Management"
        assert any(f.startswith("unrecognized_degree_level:") for f in flags)

    asyncio.run(_run())


def test_build_fields_gbp_row_has_no_conversion_flag() -> None:
    row = _base_row()

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert fields.fees.tuition_annual_gbp == 12000
        assert not any(f.startswith("converted_from:") for f in flags)

    asyncio.run(_run())


def test_build_fields_converts_non_gbp_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rate(client, currency, cache):
        return 0.75

    monkeypatch.setattr(import_service, "get_gbp_rate", fake_rate)
    row = _base_row(**{"Annual Tuition": "1000", "Currency": "USD"})

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert fields.fees.tuition_annual_gbp == 750
        assert "converted_from:USD" in flags

    asyncio.run(_run())


def test_build_fields_blank_tuition_defaults_to_zero() -> None:
    row = _base_row(**{"Annual Tuition": ""})

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert fields.fees.tuition_annual_gbp == 0

    asyncio.run(_run())


def test_build_fields_blank_intakes_defaults_to_not_specified() -> None:
    row = _base_row(**{"Intakes": ""})

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert fields.course_details.intakes == ["Not specified"]

    asyncio.run(_run())


def test_build_fields_blank_campus_stays_empty_string() -> None:
    """campus is deliberately never auto-filled -- CRM has no reliable
    campus data at all (crm_client.py), always left blank for the data
    team to fill in by hand."""
    row = _base_row(**{"Campus": ""})

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert fields.course_details.campus == ""

    asyncio.run(_run())


def test_build_fields_blank_required_fields_become_na_placeholder() -> None:
    """duration/study_mode/academic are fields the admin form itself
    requires non-blank -- if the CRM genuinely has no data, "N/A" stands
    in (t_required) rather than a blank string that no manual edit could
    legitimately produce again through the form's own required-field
    rule."""
    row = _base_row(**{"Duration": "", "Study Mode": "", "Academic Requirement": ""})

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert fields.course_details.duration == "N/A"
        assert fields.course_details.study_mode == "N/A"
        assert fields.entry_requirements.academic == "N/A"
        assert "no_crm_data:duration" in flags
        assert "no_crm_data:study_mode" in flags
        assert "no_crm_data:academic" in flags

    asyncio.run(_run())


def test_build_fields_truncates_overflowing_academic_requirement() -> None:
    row = _base_row(**{"Academic Requirement": "x" * 1200})

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert len(fields.entry_requirements.academic) == 1000
        assert any(f.startswith("truncated_academic:") for f in flags)

    asyncio.run(_run())


def test_build_fields_truncates_overflowing_english_notes() -> None:
    row = _base_row(**{"English Notes": "y" * 600})

    async def _run() -> None:
        flags: list[str] = []
        fields = await import_service.build_fields(row, flags, None, {})
        assert len(fields.entry_requirements.english_notes) == 500
        assert any(f.startswith("truncated_english_notes:") for f in flags)

    asyncio.run(_run())


def test_build_fields_no_scholarship_when_name_blank() -> None:
    row = _base_row()

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert fields.scholarships == []

    asyncio.run(_run())


def test_build_fields_builds_scholarship_when_name_present() -> None:
    row = _base_row(
        **{
            "Scholarship Name": "Merit Award",
            "Scholarship Eligibility": "Top 10%",
            "Scholarship Amount": "2000",
        }
    )

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert len(fields.scholarships) == 1
        assert fields.scholarships[0].name == "Merit Award"
        assert fields.scholarships[0].amount == "2000 GBP"

    asyncio.run(_run())


def test_build_fields_splits_required_documents() -> None:
    row = _base_row(**{"Required Documents": "Passport, Transcript; Reference"})

    async def _run() -> None:
        fields = await import_service.build_fields(row, [], None, {})
        assert fields.entry_requirements.required_documents == [
            "Passport",
            "Transcript",
            "Reference",
        ]

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Layer 2: CSV parsing / grouping
# ---------------------------------------------------------------------------

_VALID_HEADER = (
    "University,Campus,Country,Course Name,Degree Level,Currency,Annual Tuition,Intakes,"
    "Duration,Study Mode,Programme Period,Academic Requirement,English Test Type,"
    "English Min Score,English Notes,Country-Specific Requirements,Required Documents,"
    "Additional Requirements,Deposit Amount,Deposit Notes,Scholarship Name,"
    "Scholarship Eligibility,Scholarship Amount,University Accommodation,Private Accommodation"
)


def test_parse_rows_rejects_csv_missing_required_columns() -> None:
    csv_bytes = b"University,Course Name\nTest Uni,MBA\n"
    with pytest.raises(import_service.InvalidCsvError) as exc_info:
        import_service.parse_rows(csv_bytes)
    assert "Campus" in exc_info.value.missing_columns


def test_parse_rows_returns_rows_for_valid_header() -> None:
    csv_bytes = (
        _VALID_HEADER
        + "\n"
        + "Test Uni,Main,UK,MBA,Postgraduate,GBP,12000,Jan 2027"
        + ",1yr,Full-time,,2:2,IELTS,6.5,,,,,,,,,,,\n"
    ).encode()
    rows = import_service.parse_rows(csv_bytes)
    assert len(rows) == 1
    assert rows[0]["University"] == "Test Uni"


def test_build_groups_excludes_blank_university_rows() -> None:
    rows = [
        {"University": "Uni A", "Campus": "Main", "Country": "UK"},
        {"University": "", "Campus": "Main", "Country": "UK"},
    ]
    groups = import_service.build_groups(rows)
    assert len(groups) == 1
    assert groups[0].university == "Uni A"


def test_build_groups_sorts_by_course_count_descending() -> None:
    rows = [{"University": "Small Uni", "Campus": "", "Country": "UK"}] + [
        {"University": "Big Uni", "Campus": "", "Country": "UK"}
    ] * 3
    groups = import_service.build_groups(rows)
    assert groups[0].university == "Big Uni"
    assert groups[0].course_count == 3
    assert groups[1].university == "Small Uni"
    assert groups[1].course_count == 1


def test_build_groups_separates_by_campus_within_same_university() -> None:
    rows = [
        {"University": "Uni A", "Campus": "North", "Country": "UK"},
        {"University": "Uni A", "Campus": "South", "Country": "UK"},
    ]
    groups = import_service.build_groups(rows)
    assert {g.campus for g in groups} == {"North", "South"}


# ---------------------------------------------------------------------------
# Layer 3: sessions / mapping / validate / commit
# ---------------------------------------------------------------------------


class FakeRedis:
    """Minimal stand-in for redis.asyncio.Redis -- just enough of .get/.set
    for the JSON-blob-per-key usage in course_entry_import.py."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    async def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value.encode()

    async def eval(self, *args: object, **kwargs: object) -> int:
        # commit_session (app/services/course_entry_import.py) releases
        # course_import_lock via a Lua eval on every exit path -- these
        # service-layer tests never acquire that lock in the first place
        # (that happens in the route, tested separately), so a no-op
        # stand-in is enough; the real Redis eval script is exercised by
        # the route-level lock tests instead.
        return 0


def _entry(entry_id: int, master_university_id: str, fields: CourseEntryFields) -> CourseEntry:
    return CourseEntry(
        id=entry_id,
        master_university_id=master_university_id,
        course_name=fields.course_details.course_name,
        degree_level=fields.course_details.degree_level,
        fields=fields,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )


def _valid_csv_bytes(rows: list[dict]) -> bytes:
    fieldnames = _VALID_HEADER.split(",")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        full = {name: "" for name in fieldnames}
        full.update(row)
        writer.writerow(full)
    return buf.getvalue().encode()


def test_create_session_persists_metadata_and_groups(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)
    redis = FakeRedis()
    csv_bytes = _valid_csv_bytes(
        [{"University": "Uni A", "Campus": "Main", "Country": "UK", "Course Name": "MBA"}]
    )

    async def _run():
        return await import_service.create_session(redis, "data.csv", csv_bytes)

    session = asyncio.run(_run())
    assert session.total_rows == 1
    assert session.groups[0].university == "Uni A"
    assert (tmp_path / f"{session.session_id}.csv").exists()


def test_create_session_invalid_csv_writes_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)
    redis = FakeRedis()

    async def _run():
        with pytest.raises(import_service.InvalidCsvError):
            await import_service.create_session(redis, "bad.csv", b"University,Course Name\nX,Y\n")

    asyncio.run(_run())
    assert redis.store == {}
    assert list(tmp_path.iterdir()) == []


def test_get_session_unknown_raises_not_found() -> None:
    redis = FakeRedis()

    async def _run():
        with pytest.raises(import_service.SessionNotFoundError):
            await import_service.get_session(redis, "imp-doesnotexist")

    asyncio.run(_run())


def test_rows_to_csv_bytes_round_trips_through_parse_rows() -> None:
    rows = [
        {
            "University": "Uni A",
            "Campus": "Main",
            "Country": "UK",
            "Course Name": "MBA",
            "Degree Level": "Postgraduate",
            "Currency": "GBP",
            "Annual Tuition": "12000",
            "Intakes": "Jan 2027",
        }
    ]
    csv_bytes = import_service._rows_to_csv_bytes(rows)
    parsed = import_service.parse_rows(csv_bytes)
    assert parsed == rows


def test_rows_to_csv_bytes_empty_list_still_has_required_header() -> None:
    csv_bytes = import_service._rows_to_csv_bytes([])
    # parse_rows itself validates the required columns are present -- an
    # empty CRM response must not crash create_session_from_crm downstream.
    assert import_service.parse_rows(csv_bytes) == []


def test_create_session_from_crm_persists_a_real_session(tmp_path, monkeypatch) -> None:
    """create_session_from_crm delegates the actual real-CRM HTTP work to
    crm_client.fetch_crm_courses (tested on its own in test_crm_client.py)
    -- this only proves the session gets built correctly from whatever rows
    that returns."""
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    async def fake_fetch_crm_courses(client, redis, settings, page_size=500):
        return [
            {
                "University": "Uni A",
                "Campus": "",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
                "_crm_course_id": "501",
                "_crm_university_id": "77",
            }
        ]

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_courses", fake_fetch_crm_courses)

    redis = FakeRedis()

    async def _run():
        return await import_service.create_session_from_crm(redis, None, get_settings())

    session = asyncio.run(_run())
    assert session.total_rows == 1
    assert session.groups[0].university == "Uni A"
    assert session.filename == "crm-sync.csv"


# ---------------------------------------------------------------------------
# list_crm_intakes -- real CRM intake picker (2026-10, real user request:
# scope a sync to specific intakes instead of always pulling everything,
# including old/closed intakes like 2025).
# ---------------------------------------------------------------------------


def test_list_crm_intakes_maps_real_crm_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_crm_intakes(client, redis, settings):
        return [
            {"id": 65, "name": "September 2027", "status": True, "deadline": None},
            {"id": 44, "name": "2025", "status": False, "deadline": None},
        ]

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_intakes", fake_fetch_crm_intakes)
    redis = FakeRedis()

    async def _run():
        return await import_service.list_crm_intakes(redis, get_settings())

    intakes = asyncio.run(_run())
    assert intakes == [
        import_service.IntakeOption(id=65, name="September 2027", is_open=True),
        import_service.IntakeOption(id=44, name="2025", is_open=False),
    ]


def test_list_crm_intakes_skips_rows_missing_id_or_name(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_crm_intakes(client, redis, settings):
        return [
            {"id": 65, "name": "September 2027", "status": True},
            {"id": None, "name": "broken", "status": True},
            {"id": 44, "name": "", "status": False},
        ]

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_intakes", fake_fetch_crm_intakes)
    redis = FakeRedis()

    async def _run():
        return await import_service.list_crm_intakes(redis, get_settings())

    intakes = asyncio.run(_run())
    assert len(intakes) == 1
    assert intakes[0].id == 65


# ---------------------------------------------------------------------------
# Background CRM sync (start_sync_from_crm / run_sync_from_crm /
# get_sync_status) -- the real fix for the sync step running inline in the
# HTTP request (see course_entry_import.py's own comment on these
# functions): survives the tab closing, reports live progress.
# ---------------------------------------------------------------------------


def test_get_sync_status_unknown_id_reads_back_not_started() -> None:
    redis = FakeRedis()

    async def _run():
        return await import_service.get_sync_status(redis, "sync-doesnotexist")

    status = asyncio.run(_run())
    assert status.status == "not_started"
    assert status.sync_id == "sync-doesnotexist"


def test_start_sync_from_crm_seeds_processing_status() -> None:
    redis = FakeRedis()

    async def _run():
        started = await import_service.start_sync_from_crm(redis, "sync-abc")
        polled = await import_service.get_sync_status(redis, "sync-abc")
        return started, polled

    started, polled = asyncio.run(_run())
    assert started.status == "processing"
    assert polled.status == "processing"
    assert polled.sync_id == "sync-abc"


def test_run_sync_from_crm_reports_progress_and_creates_a_session(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    async def fake_fetch_crm_courses(
        client, redis, settings, page_size=500, on_progress=None, intake_ids=None
    ):
        # Simulates 2 real pages, each reporting progress -- run_sync_from_crm
        # must have actually wired on_progress through, not silently dropped it.
        if on_progress is not None:
            await on_progress(1, 2)
            await on_progress(2, 2)
        return [
            {
                "University": "Uni A",
                "Campus": "",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
                "_crm_course_id": "501",
                "_crm_university_id": "77",
            },
            {
                "University": "Uni A",
                "Campus": "",
                "Country": "UK",
                "Course Name": "BSc",
                "Degree Level": "Undergraduate",
                "Currency": "GBP",
                "Annual Tuition": "18000",
                "Intakes": "Sep 2026",
                "_crm_course_id": "502",
                "_crm_university_id": "77",
            },
        ]

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_courses", fake_fetch_crm_courses)
    redis = FakeRedis()

    async def _run():
        await import_service.start_sync_from_crm(redis, "sync-real")
        await import_service.run_sync_from_crm(redis, get_settings(), "sync-real")
        return await import_service.get_sync_status(redis, "sync-real")

    status = asyncio.run(_run())
    assert status.status == "done"
    assert status.fetched_rows == 2
    assert status.total_rows == 2
    assert status.session_id is not None
    # The session it created is real and immediately fetchable.
    session = asyncio.run(import_service.get_session(redis, status.session_id))
    assert session.total_rows == 2


def test_run_sync_from_crm_threads_intake_ids_to_fetch_crm_courses(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)
    captured: dict[str, object] = {}

    async def fake_fetch_crm_courses(
        client, redis, settings, page_size=500, on_progress=None, intake_ids=None
    ):
        captured["intake_ids"] = intake_ids
        return []

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_courses", fake_fetch_crm_courses)
    redis = FakeRedis()

    async def _run():
        await import_service.start_sync_from_crm(redis, "sync-scoped")
        await import_service.run_sync_from_crm(
            redis, get_settings(), "sync-scoped", intake_ids=[55, 49]
        )

    asyncio.run(_run())
    assert captured["intake_ids"] == [55, 49]


def test_run_sync_from_crm_marks_failed_on_crm_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    async def failing_fetch(
        client, redis, settings, page_size=500, on_progress=None, intake_ids=None
    ):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(import_service.crm_client, "fetch_crm_courses", failing_fetch)
    redis = FakeRedis()

    async def _run():
        await import_service.start_sync_from_crm(redis, "sync-fail")
        await import_service.run_sync_from_crm(redis, get_settings(), "sync-fail")
        return await import_service.get_sync_status(redis, "sync-fail")

    status = asyncio.run(_run())
    assert status.status == "failed"
    assert status.error is not None
    assert status.session_id is None


@pytest.mark.parametrize(
    "source_key,expected",
    [
        ("crm:34", 34),
        ("crm:0", 0),
        ("crm:", None),
        ("crm:abc", None),
        ("Test Uni A||Main", None),
        ("", None),
    ],
)
def test_parse_crm_university_id(source_key: str, expected: int | None) -> None:
    assert import_service._parse_crm_university_id(source_key) == expected


def test_mapping_round_trip_and_merge() -> None:
    """Mapping is global/persistent now (Postgres, not a per-session Redis
    key) -- get_mapping returns EVERY decision ever made, so this checks
    for its own test-only keys rather than asserting the whole table is
    empty (real usage will have real rows in it). master_university_id is
    a real FK (ON DELETE SET NULL, not unenforced) -- an arbitrary made-up
    id would fail the insert, so this fetches one real row to map against."""
    engine = _real_engine()
    key_a, key_b = "Test Uni A||Main", "Test Uni B||"

    async def _run():
        try:
            async with engine.connect() as conn:
                real_id = (
                    await conn.execute(
                        text("SELECT master_university_id FROM university_metadata LIMIT 1")
                    )
                ).scalar_one()

            before = await import_service.get_mapping(engine)
            assert key_a not in before and key_b not in before

            first = await import_service.update_mapping(
                engine,
                {
                    key_a: import_service.MappingEntry(
                        master_university_id=real_id, university_name="Uni A"
                    )
                },
            )
            assert first[key_a].master_university_id == real_id

            second = await import_service.update_mapping(
                engine, {key_b: import_service.MappingEntry(skipped=True)}
            )
            # Both the earlier decision and the new one are present -- a
            # partial update never drops prior mapping decisions.
            assert second[key_a].master_university_id == real_id
            assert second[key_b].skipped is True
        finally:
            await _cleanup_mapping(engine, key_a, key_b)
            await engine.dispose()

    asyncio.run(_run())


class _RecordingEngine:
    """Stands in for AsyncEngine -- course_entries.list_course_entries and
    create_course_entry are monkeypatched directly, so this only needs to be
    a distinguishable placeholder object, never actually queried."""


def test_process_row_unmapped_university_is_skipped() -> None:
    row = _base_row()

    async def _run():
        return await import_service._process_row(
            row, 0, {}, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "skipped_unmapped_university"


def test_process_row_empty_university_is_skipped() -> None:
    row = _base_row(**{"University": ""})

    async def _run():
        return await import_service._process_row(
            row, 0, {}, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "skipped_empty_university"


def test_process_row_mapping_marked_skip_is_skipped() -> None:
    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = {"Uni A||Main": import_service.MappingEntry(skipped=True)}

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "skipped_university_marked_skip"


def _mapping_for(university: str, campus: str, university_id: str = "um-1") -> dict:
    return {
        import_service.group_key(university, campus): import_service.MappingEntry(
            master_university_id=university_id, university_name=university
        )
    }


def test_process_row_dry_run_reports_would_import(monkeypatch) -> None:
    async def fake_list_course_entries(engine, master_university_id):
        return []

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "would_import"


def test_process_row_commit_true_calls_create_course_entry(monkeypatch) -> None:
    async def fake_list_course_entries(engine, master_university_id):
        return []

    created = {}

    async def fake_create_course_entry(
        engine,
        master_university_id,
        fields,
        source="manual",
        crm_course_id=None,
        crm_university_id=None,
    ):
        created["master_university_id"] = master_university_id
        created["fields"] = fields
        created["source"] = source
        return _entry(42, master_university_id, fields)

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fake_create_course_entry)

    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=True
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "imported"
    assert outcome.entry_id == 42
    assert created["master_university_id"] == "um-1"
    # Bulk-imported rows are tagged source='crm' (CSV backfill or a future
    # CRM sync both go through this same pipeline) -- distinct from
    # source='manual' rows the one-at-a-time CourseEntryForm creates, so
    # course_entries.py's removal-detection flow can tell them apart.
    assert created["source"] == "crm"


def test_process_row_identical_existing_entry_is_unchanged(monkeypatch) -> None:
    """A row matching an existing course AND carrying the exact same field
    values is a real no-op -- neither create_course_entry nor
    update_course_entry should ever be called for it."""
    row = _base_row(**{"University": "Uni A", "Campus": "Main"})

    async def fake_list_course_entries(engine, master_university_id):
        existing_fields = await import_service.build_fields(row, [], None, {})
        return [_entry(1, master_university_id, existing_fields)]

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("create/update_course_entry should not be called when nothing changed")

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fail_if_called)
    monkeypatch.setattr(import_service, "update_course_entry", fail_if_called)

    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=True
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "unchanged"


def test_process_row_existing_entry_with_different_values_is_updated(monkeypatch) -> None:
    """A row matching an existing course but carrying a DIFFERENT tuition
    updates just that field, in place -- create_course_entry is never
    called (this is an update, not a fresh insert)."""
    existing_fields = CourseEntryFields.model_validate(
        {
            "course_details": {
                "course_name": "MBA",
                "degree_level": "Postgraduate",
                "duration": "1 year",
                "intakes": ["January 2027"],
                "study_mode": "Full-time",
                "campus": "Main Campus",
            },
            "entry_requirements": {"academic": "2:2 or above", "required_documents": []},
            "fees": {"tuition_annual_gbp": 10000},  # row below says 12000
            "scholarships": [],
            "accommodation": {},
            "important_dates": {},
            "enrolment": {},
        }
    )

    async def fake_list_course_entries(engine, master_university_id):
        return [_entry(1, master_university_id, existing_fields)]

    updated = {}

    async def fake_update_course_entry(
        engine, master_university_id, entry_id, fields, crm_course_id=None, crm_university_id=None
    ):
        updated["entry_id"] = entry_id
        updated["fields"] = fields
        return _entry(entry_id, master_university_id, fields)

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("create_course_entry should not be called for an update")

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fail_if_called)
    monkeypatch.setattr(import_service, "update_course_entry", fake_update_course_entry)

    row = _base_row(**{"University": "Uni A", "Campus": "Main"})  # tuition 12000
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=True
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "updated"
    assert outcome.entry_id == 1
    assert updated["fields"].fees.tuition_annual_gbp == 12000
    assert any(f.startswith("updated_field:tuition_annual_gbp") for f in outcome.flags)


def test_process_row_update_never_erases_existing_value_with_blank(monkeypatch) -> None:
    """The blank-safe merge guarantee: an existing course has accommodation
    info the CSV/CRM row doesn't carry (it's always blank in the real
    source data) -- a re-import must NEVER erase it."""
    existing_fields = CourseEntryFields.model_validate(
        {
            "course_details": {
                "course_name": "MBA",
                "degree_level": "Postgraduate",
                "duration": "1 year",
                "intakes": ["January 2027"],
                "study_mode": "Full-time",
                "campus": "Main Campus",
            },
            "entry_requirements": {"academic": "2:2 or above", "required_documents": []},
            "fees": {
                "tuition_annual_gbp": 12000
            },  # matches the row -- isolate to accommodation only
            "scholarships": [],
            "accommodation": {
                "university_accommodation": "Guaranteed for first-year students",
                "private_accommodation": None,
            },
            "important_dates": {},
            "enrolment": {},
        }
    )

    async def fake_list_course_entries(engine, master_university_id):
        return [_entry(1, master_university_id, existing_fields)]

    updated = {}

    async def fake_update_course_entry(
        engine, master_university_id, entry_id, fields, crm_course_id=None, crm_university_id=None
    ):
        updated["fields"] = fields
        return _entry(entry_id, master_university_id, fields)

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("create_course_entry should not be called for an update")

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fail_if_called)
    monkeypatch.setattr(import_service, "update_course_entry", fake_update_course_entry)

    # _base_row() never sets University/Private Accommodation -- blank, same
    # as the real CSV's 100%-blank Accommodation columns.
    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=True
        )

    outcome = asyncio.run(_run())
    # existing_fields leaves english_test_type/english_min_score at their
    # Pydantic default (None) -- _base_row() supplies real IELTS/6.5 values,
    # so THAT'S what triggers a real "updated" outcome here; accommodation
    # was deliberately left as the one field the row itself never supplies.
    assert outcome.outcome == "updated"
    assert (
        updated["fields"].accommodation.university_accommodation
        == "Guaranteed for first-year students"
    )


def test_merge_never_lets_na_placeholder_overwrite_a_real_value() -> None:
    """Real regression risk from t_required's "N/A" placeholder (real
    fields the CRM genuinely has no data for): a human manually fixes a
    course's duration after import, the CRM still has no data for it on
    the NEXT sync (so the row builds duration="N/A" again) -- that must
    never clobber the human's real value, exactly like a genuine blank
    string never would."""
    old = CourseEntryFields.model_validate(
        {
            "course_details": {
                "course_name": "MBA",
                "degree_level": "Postgraduate",
                "duration": "1 year full-time",  # human-corrected real value
                "intakes": ["January 2027"],
                "study_mode": "Full-time",
                "campus": "Main Campus",
            },
            "entry_requirements": {"academic": "2:2 or above", "required_documents": []},
            "fees": {"tuition_annual_gbp": 12000},
            "scholarships": [],
            "accommodation": {},
            "important_dates": {},
            "enrolment": {},
        }
    )
    new = CourseEntryFields.model_validate(
        {
            "course_details": {
                "course_name": "MBA",
                "degree_level": "Postgraduate",
                "duration": "N/A",  # CRM still has no real data this sync
                "intakes": ["January 2027"],
                "study_mode": "Full-time",
                "campus": "Main Campus",
            },
            "entry_requirements": {"academic": "2:2 or above", "required_documents": []},
            "fees": {"tuition_annual_gbp": 12000},
            "scholarships": [],
            "accommodation": {},
            "important_dates": {},
            "enrolment": {},
        }
    )
    merged, changed = import_service.merge_course_fields(old, new)
    assert merged.course_details.duration == "1 year full-time"
    assert "duration" not in changed


def test_merge_preserves_confirmed_no_scholarship_through_a_resync() -> None:
    """no_scholarship is manual-only (CourseEntryForm, never build_fields)
    -- a human confirming "genuinely none" for this course must survive
    every later CRM sync, which always sends no_scholarship=False by
    default (it has no concept of this field at all)."""
    base = {
        "course_details": {
            "course_name": "MBA",
            "degree_level": "Postgraduate",
            "duration": "1 year",
            "intakes": ["January 2027"],
            "study_mode": "Full-time",
            "campus": "Main Campus",
        },
        "entry_requirements": {"academic": "2:2 or above", "required_documents": []},
        "fees": {"tuition_annual_gbp": 12000},
        "scholarships": [],
        "accommodation": {},
        "important_dates": {},
        "enrolment": {},
    }
    old = CourseEntryFields.model_validate(base | {"no_scholarship": True})
    new = CourseEntryFields.model_validate(base)  # a real CRM row, no_scholarship always False
    merged, _ = import_service.merge_course_fields(old, new)
    assert merged.no_scholarship is True


def test_process_row_second_identical_row_in_same_run_is_duplicate_in_csv(monkeypatch) -> None:
    """A row matching an EARLIER row from the same CSV (not the database,
    which is empty here) is a distinct outcome -- skipped_duplicate_in_csv,
    never conflated with a real skipped_duplicate_in_db."""

    async def fake_list_course_entries(engine, master_university_id):
        return []

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")
    existing_cache: dict = {}
    seen_cache: dict = {}
    seen_crm_cache: dict = {}

    async def _run():
        first = await import_service._process_row(
            row,
            0,
            mapping,
            _RecordingEngine(),
            None,
            {},
            existing_cache,
            seen_cache,
            seen_crm_cache,
            commit=False,
        )
        second = await import_service._process_row(
            row,
            1,
            mapping,
            _RecordingEngine(),
            None,
            {},
            existing_cache,
            seen_cache,
            seen_crm_cache,
            commit=False,
        )
        return first, second

    first, second = asyncio.run(_run())
    assert first.outcome == "would_import"
    assert second.outcome == "skipped_duplicate_in_csv"


def test_process_row_fx_error_is_skipped_not_raised(monkeypatch) -> None:
    async def fake_list_course_entries(engine, master_university_id):
        return []

    async def failing_build_fields(row, flags, client, fx_cache):
        raise ValueError("no FX rate available for 'XYZ'")

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "build_fields", failing_build_fields)

    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "skipped_fx_error"
    assert outcome.error is not None


def test_process_row_invalid_fields_is_skipped_invalid(monkeypatch) -> None:
    async def fake_list_course_entries(engine, master_university_id):
        return []

    async def failing_build_fields(row, flags, client, fx_cache):
        raise ValidationError.from_exception_data("CourseEntryFields", [])

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "build_fields", failing_build_fields)

    row = _base_row(**{"University": "Uni A", "Campus": "Main"})
    mapping = _mapping_for("Uni A", "Main")

    async def _run():
        return await import_service._process_row(
            row, 0, mapping, _RecordingEngine(), None, {}, {}, {}, {}, commit=False
        )

    outcome = asyncio.run(_run())
    assert outcome.outcome == "skipped_invalid"


async def _fetch_real_university_id(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        return (
            await conn.execute(text("SELECT master_university_id FROM university_metadata LIMIT 1"))
        ).scalar_one()


def test_validate_session_reports_aggregate_counts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    async def fake_list_course_entries(engine, master_university_id):
        return []

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)

    redis = FakeRedis()
    engine = _real_engine()
    key_a, key_b = "Test Uni A||Main", "Test Uni B||"
    csv_bytes = _valid_csv_bytes(
        [
            {
                "University": "Test Uni A",
                "Campus": "Main",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
            },
            {
                "University": "Test Uni B",
                "Campus": "",
                "Country": "UK",
                "Course Name": "",  # blank course name -> skipped
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
            },
        ]
    )

    async def _run():
        real_id = await _fetch_real_university_id(engine)
        try:
            session = await import_service.create_session(redis, "data.csv", csv_bytes)
            await import_service.update_mapping(
                engine,
                {
                    key_a: import_service.MappingEntry(master_university_id=real_id),
                    key_b: import_service.MappingEntry(master_university_id=real_id),
                },
            )
            return await import_service.validate_session(engine, redis, session.session_id)
        finally:
            await _cleanup_mapping(engine, key_a, key_b)
            await engine.dispose()

    report = asyncio.run(_run())
    assert report.total_rows == 2
    assert report.counts["would_import"] == 1
    assert report.counts["skipped_empty_course_name"] == 1


def test_export_validation_csv_includes_every_row_uncapped(tmp_path, monkeypatch) -> None:
    """validate_session's samples cap at _SAMPLE_LIMIT (25) per outcome --
    export_validation_csv must not, since it exists specifically so an
    admin can audit more rows than that by hand."""
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(import_service, "_SAMPLE_LIMIT", 2)

    async def fake_list_course_entries(engine, master_university_id):
        return []

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)

    redis = FakeRedis()
    engine = _real_engine()
    key_a = "Test Uni A||Main"
    # 5 identical rows for the same university -- 1 would_import, 4
    # skipped_duplicate_in_csv, well past the (monkeypatched) sample cap of 2.
    csv_bytes = _valid_csv_bytes(
        [
            {
                "University": "Test Uni A",
                "Campus": "Main",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
            }
        ]
        * 5
    )

    async def _run():
        real_id = await _fetch_real_university_id(engine)
        try:
            session = await import_service.create_session(redis, "data.csv", csv_bytes)
            await import_service.update_mapping(
                engine, {key_a: import_service.MappingEntry(master_university_id=real_id)}
            )
            return await import_service.export_validation_csv(engine, redis, session.session_id)
        finally:
            await _cleanup_mapping(engine, key_a)
            await engine.dispose()

    csv_out = asyncio.run(_run()).decode("utf-8")
    lines = [line for line in csv_out.splitlines() if line]
    assert lines[0] == "row_index,university,course_name,outcome,flags,error"
    assert len(lines) == 6  # header + 5 rows, none capped
    assert sum(1 for line in lines[1:] if "skipped_duplicate_in_csv" in line) == 4


def test_commit_session_updates_status_to_done(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    async def fake_list_course_entries(engine, master_university_id):
        return []

    async def fake_create_course_entry(
        engine,
        master_university_id,
        fields,
        source="manual",
        crm_course_id=None,
        crm_university_id=None,
    ):
        return _entry(1, master_university_id, fields)

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fake_create_course_entry)

    redis = FakeRedis()
    engine = _real_engine()
    key_a = "Test Uni A||Main"
    csv_bytes = _valid_csv_bytes(
        [
            {
                "University": "Test Uni A",
                "Campus": "Main",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
            }
        ]
    )

    async def _run():
        real_id = await _fetch_real_university_id(engine)
        try:
            session = await import_service.create_session(redis, "data.csv", csv_bytes)
            await import_service.update_mapping(
                engine, {key_a: import_service.MappingEntry(master_university_id=real_id)}
            )
            await import_service.commit_session(engine, get_settings(), redis, session.session_id)
            return await import_service.get_commit_status(redis, session.session_id)
        finally:
            await _cleanup_mapping(engine, key_a)
            await engine.dispose()

    status = asyncio.run(_run())
    assert status.status == "done"
    assert status.counts["imported"] == 1


async def _fetch_two_real_university_ids(engine: AsyncEngine) -> tuple[str, str]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text("SELECT master_university_id FROM university_metadata LIMIT 2"))
        ).all()
    return rows[0].master_university_id, rows[1].master_university_id


def test_commit_session_never_flags_removal_for_a_university_this_run_never_saw(
    tmp_path, monkeypatch
) -> None:
    """Real incident, 2026-09-27: removal-detection used to run for EVERY
    currently-mapped university, defaulting to an empty seen-set for any
    this run's own CSV didn't happen to include -- flagging 5,827 real,
    still-current courses across 5 universities as pending_removal in one
    commit, because each was mapped but simply absent from that
    particular session's row set (a stale/older session re-committed
    after a mapping decision was added later, not a real CRM removal).

    This proves the fix directly: university B is mapped (a real,
    persistent mapping decision) but has ZERO rows in THIS session's CSV
    -- sync_crm_seen must never be called for it at all, so its existing
    courses' pending_removal state is left completely untouched."""
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    sync_crm_seen_calls: dict[str, set[int]] = {}

    async def fake_list_course_entries(engine, master_university_id):
        return []

    async def fake_create_course_entry(
        engine,
        master_university_id,
        fields,
        source="manual",
        crm_course_id=None,
        crm_university_id=None,
    ):
        return _entry(1, master_university_id, fields)

    async def fake_sync_crm_seen(engine, master_university_id, seen_crm_ids):
        sync_crm_seen_calls[master_university_id] = seen_crm_ids

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fake_create_course_entry)
    monkeypatch.setattr(import_service, "sync_crm_seen", fake_sync_crm_seen)

    redis = FakeRedis()
    engine = _real_engine()
    key_a, key_b = "crm:9001", "crm:9002"
    # Only university A's group has any rows in this session -- B is
    # mapped (persisted, real) but genuinely absent from this particular
    # CSV, exactly like a stale re-committed session would be.
    # import_service._rows_to_csv_bytes (not _valid_csv_bytes/_VALID_HEADER,
    # which has no _crm_course_id/_crm_university_id columns) -- this is
    # the real shape crm_client.crm_record_to_row produces.
    csv_bytes = import_service._rows_to_csv_bytes(
        [
            {
                "University": "Real CRM University A",
                "Campus": "",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
                "_crm_course_id": "501",
                "_crm_university_id": "9001",
            }
        ]
    )

    async def _run():
        real_id_a, real_id_b = await _fetch_two_real_university_ids(engine)
        try:
            session = await import_service.create_session(redis, "data.csv", csv_bytes)
            await import_service.update_mapping(
                engine,
                {
                    key_a: import_service.MappingEntry(master_university_id=real_id_a),
                    key_b: import_service.MappingEntry(master_university_id=real_id_b),
                },
            )
            await import_service.commit_session(engine, get_settings(), redis, session.session_id)
            return real_id_a, real_id_b
        finally:
            await _cleanup_mapping(engine, key_a, key_b)
            await engine.dispose()

    real_id_a, real_id_b = asyncio.run(_run())
    assert real_id_a in sync_crm_seen_calls  # this run really did see it
    assert sync_crm_seen_calls[real_id_a] == {501}
    assert real_id_b not in sync_crm_seen_calls  # never touched -- the real fix


def test_commit_session_missing_session_sets_failed_status() -> None:
    redis = FakeRedis()

    async def _run():
        await import_service.commit_session(
            _RecordingEngine(), get_settings(), redis, "imp-missing"
        )
        return await import_service.get_commit_status(redis, "imp-missing")

    status = asyncio.run(_run())
    assert status.status == "failed"


def test_commit_session_retry_is_idempotent_via_dedup(tmp_path, monkeypatch) -> None:
    """A second commit_session call for the same session (e.g. after a
    crash) must not double-insert an already-imported row -- the dedup
    check reads real existing entries, so this simulates that by returning
    the previously-created row (with identical fields, so the second pass
    sees "unchanged", not another insert) on the second
    list_course_entries call."""
    monkeypatch.setattr(import_service, "_UPLOAD_DIR", tmp_path)

    created_rows: list[CourseEntryFields] = []

    async def fake_list_course_entries(engine, master_university_id):
        return [_entry(i + 1, master_university_id, f) for i, f in enumerate(created_rows)]

    async def fake_create_course_entry(
        engine,
        master_university_id,
        fields,
        source="manual",
        crm_course_id=None,
        crm_university_id=None,
    ):
        created_rows.append(fields)
        return _entry(len(created_rows), master_university_id, fields)

    monkeypatch.setattr(import_service, "list_course_entries", fake_list_course_entries)
    monkeypatch.setattr(import_service, "create_course_entry", fake_create_course_entry)

    redis = FakeRedis()
    engine = _real_engine()
    key_a = "Test Uni A||Main"
    csv_bytes = _valid_csv_bytes(
        [
            {
                "University": "Test Uni A",
                "Campus": "Main",
                "Country": "UK",
                "Course Name": "MBA",
                "Degree Level": "Postgraduate",
                "Currency": "GBP",
                "Annual Tuition": "12000",
                "Intakes": "Jan 2027",
            }
        ]
    )

    async def _run():
        real_id = await _fetch_real_university_id(engine)
        try:
            session = await import_service.create_session(redis, "data.csv", csv_bytes)
            await import_service.update_mapping(
                engine, {key_a: import_service.MappingEntry(master_university_id=real_id)}
            )
            await import_service.commit_session(engine, get_settings(), redis, session.session_id)
            await import_service.commit_session(engine, get_settings(), redis, session.session_id)
            return await import_service.get_commit_status(redis, session.session_id)
        finally:
            await _cleanup_mapping(engine, key_a)
            await engine.dispose()

    status = asyncio.run(_run())
    assert len(created_rows) == 1  # not 2
    # The second commit_session call's fake_list_course_entries returns the
    # row the first call really inserted, with identical field values --
    # a real no-op, not a re-update or a duplicate-in-csv false positive.
    assert status.counts["unchanged"] == 1


# ---------------------------------------------------------------------------
# Layer 4: route tests -- service layer mocked, same style as
# test_course_entries.py.
# ---------------------------------------------------------------------------


def test_route_start_sync_schedules_background_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /sync returns immediately (202) with a real sync_id -- the
    actual CRM pull happens in a BackgroundTask, exactly like
    commit_session, so it survives the request/tab closing."""
    captured: dict[str, object] = {}

    async def fake_run_sync_from_crm(redis, settings, sync_id, intake_ids=None):
        captured["sync_id"] = sync_id
        captured["intake_ids"] = intake_ids

    monkeypatch.setattr(import_service, "run_sync_from_crm", fake_run_sync_from_crm)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sync")
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "processing"
    assert body["sync_id"].startswith("sync-")
    # TestClient drives background tasks to completion before returning.
    assert captured["sync_id"] == body["sync_id"]
    assert captured["intake_ids"] is None  # no body sent -- backward compatible


def test_route_start_sync_with_intake_ids_threads_them_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_run_sync_from_crm(redis, settings, sync_id, intake_ids=None):
        captured["intake_ids"] = intake_ids

    monkeypatch.setattr(import_service, "run_sync_from_crm", fake_run_sync_from_crm)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sync", json={"intake_ids": [55, 49]})
    assert response.status_code == 202
    assert captured["intake_ids"] == [55, 49]


def test_route_list_intakes_returns_real_crm_intakes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_crm_intakes(redis, settings):
        return [
            import_service.IntakeOption(id=65, name="September 2027", is_open=True),
            import_service.IntakeOption(id=44, name="2025", is_open=False),
        ]

    monkeypatch.setattr(import_service, "list_crm_intakes", fake_list_crm_intakes)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/intakes")
    assert response.status_code == 200
    assert response.json() == [
        {"id": 65, "name": "September 2027", "is_open": True},
        {"id": 44, "name": "2025", "is_open": False},
    ]


def test_route_get_sync_status_returns_current_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_sync_status(redis, sync_id):
        assert sync_id == "sync-abc123"
        return import_service.SyncStatus(
            sync_id=sync_id, status="processing", fetched_rows=500, total_rows=44557
        )

    monkeypatch.setattr(import_service, "get_sync_status", fake_get_sync_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sync/sync-abc123/status")
    assert response.status_code == 200
    body = response.json()
    assert body["fetched_rows"] == 500
    assert body["total_rows"] == 44557


def test_route_get_sync_status_unknown_id_returns_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sync_id that never existed (typo, expired Redis key) reads back
    as not_started rather than 404/500 -- same "missing key means fresh
    state" convention as get_commit_status."""
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sync/sync-does-not-exist/status")
    assert response.status_code == 200
    assert response.json()["status"] == "not_started"


def test_route_get_session_returns_404_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_session(redis, session_id):
        raise import_service.SessionNotFoundError(session_id)

    monkeypatch.setattr(import_service, "get_session", fake_get_session)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sessions/imp-missing")
    assert response.status_code == 404


def test_route_update_mapping_returns_merged_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mapping is global now, not nested under a session -- PUT
    /course-entries/import/mapping, no session_id in the path."""
    captured = {}

    async def fake_update_mapping(engine, updates, settings=None, redis=None):
        captured["updates"] = updates
        return updates

    monkeypatch.setattr(import_service, "update_mapping", fake_update_mapping)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put(
            "/course-entries/import/mapping",
            json={"Uni A||Main": {"master_university_id": "um-1", "university_name": "Uni A"}},
        )
    assert response.status_code == 200
    assert "Uni A||Main" in captured["updates"]
    assert response.json()["Uni A||Main"]["master_university_id"] == "um-1"


def test_route_get_mapping_returns_current_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_mapping(engine):
        return {"Uni A||Main": import_service.MappingEntry(master_university_id="um-1")}

    monkeypatch.setattr(import_service, "get_mapping", fake_get_mapping)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/mapping")
    assert response.status_code == 200
    assert response.json()["Uni A||Main"]["master_university_id"] == "um-1"


def test_route_validate_session_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_validate_session(engine, redis, session_id):
        return import_service.ValidationReport(
            total_rows=10, counts={"would_import": 8, "skipped_duplicate_in_db": 2}, samples={}
        )

    monkeypatch.setattr(import_service, "validate_session", fake_validate_session)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sessions/imp-1/validate")
    assert response.status_code == 200
    assert response.json()["counts"]["would_import"] == 8


def test_route_validate_session_returns_404_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_validate_session(engine, redis, session_id):
        raise import_service.SessionNotFoundError(session_id)

    monkeypatch.setattr(import_service, "validate_session", fake_validate_session)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sessions/imp-missing/validate")
    assert response.status_code == 404


def test_route_export_validation_csv_returns_csv_file(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_export_validation_csv(engine, redis, session_id):
        assert session_id == "imp-1"
        return b"row_index,university,course_name,outcome,flags,error\n0,Uni A,MBA,would_import,,\n"

    monkeypatch.setattr(import_service, "export_validation_csv", fake_export_validation_csv)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sessions/imp-1/validate/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "would_import" in response.text


def test_route_export_validation_csv_returns_404_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_export_validation_csv(engine, redis, session_id):
        raise import_service.SessionNotFoundError(session_id)

    monkeypatch.setattr(import_service, "export_validation_csv", fake_export_validation_csv)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sessions/imp-missing/validate/export")
    assert response.status_code == 404


def test_route_commit_session_schedules_background_task(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_session(redis, session_id):
        return import_service.ImportSession(
            session_id=session_id, filename="data.csv", total_rows=1, groups=[]
        )

    captured = {}

    async def fake_commit_session(engine, settings, redis, session_id):
        captured["session_id"] = session_id
        # The real commit_session releases course_import_lock itself in a
        # finally block (app/services/course_entry_import.py) -- this fake
        # replaces that whole function, so it must do the same or the real
        # Redis lock this route acquired stays held past this test.
        await course_import_lock.release(redis, session_id)

    monkeypatch.setattr(import_service, "get_session", fake_get_session)
    monkeypatch.setattr(import_service, "commit_session", fake_commit_session)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sessions/imp-1/commit")
    assert response.status_code == 202
    assert response.json()["status"] == "processing"
    # TestClient drives background tasks to completion before returning.
    assert captured["session_id"] == "imp-1"


def test_route_commit_session_conflict_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second commit request while course_import_lock is already held
    (real Redis, real lock -- the concurrency-safety guarantee itself)
    must be rejected immediately, before ever scheduling a background
    task, so two commits can never double-insert the same CRM course."""

    async def fake_get_session(redis, session_id):
        return import_service.ImportSession(
            session_id=session_id, filename="data.csv", total_rows=1, groups=[]
        )

    monkeypatch.setattr(import_service, "get_session", fake_get_session)

    async def _acquire() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            assert await course_import_lock.acquire(redis, "imp-holder")
        finally:
            await redis.aclose()

    async def _release() -> None:
        redis = Redis.from_url(get_settings().redis_url)
        try:
            await course_import_lock.release(redis, "imp-holder")
        finally:
            await redis.aclose()

    asyncio.run(_acquire())
    try:
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            response = client.post("/course-entries/import/sessions/imp-2/commit")
        assert response.status_code == 409
    finally:
        asyncio.run(_release())


def test_route_commit_session_returns_404_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_session(redis, session_id):
        raise import_service.SessionNotFoundError(session_id)

    monkeypatch.setattr(import_service, "get_session", fake_get_session)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/course-entries/import/sessions/imp-missing/commit")
    assert response.status_code == 404


def test_route_get_commit_status_returns_current_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_commit_status(redis, session_id):
        return import_service.CommitStatus(status="processing", processed=5, total=10)

    monkeypatch.setattr(import_service, "get_commit_status", fake_get_commit_status)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries/import/sessions/imp-1/commit-status")
    assert response.status_code == 200
    assert response.json()["processed"] == 5


# ── Auto-upload-for-scrape after CRM sync (2026-10 replacement for the
# removed autonomous agent) -- every course entry edited since its last
# push gets auto-pushed, for every university this commit run touched. ──


def test_auto_upload_pushes_every_entry_needing_scrape(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import course_entry_scrape_push

    entry_a = CourseEntry(
        id=1,
        master_university_id="uni-a",
        course_name="MBA",
        degree_level="Postgraduate",
        fields=CourseEntryFields.model_validate(
            {
                "course_details": {
                    "course_name": "MBA",
                    "degree_level": "Postgraduate",
                    "duration": "1 year",
                    "intakes": ["Sept 2026"],
                    "study_mode": "Full-time",
                    "campus": "Main",
                },
                "entry_requirements": {"academic": "2:2"},
                "fees": {"tuition_annual_gbp": 20000},
                "accommodation": {},
                "important_dates": {},
                "enrolment": {},
            }
        ),
        created_at=datetime(2026, 10, 7),
        updated_at=datetime(2026, 10, 7),
    )

    async def fake_list_needing_push(engine, master_university_id):
        return [entry_a] if master_university_id == "uni-a" else []

    pushed_calls: list[tuple[str, int]] = []

    async def fake_push(engine, settings, redis, master_university_id, entry_id):
        pushed_calls.append((master_university_id, entry_id))

    monkeypatch.setattr(import_service, "list_entries_needing_scrape_push", fake_list_needing_push)
    monkeypatch.setattr(course_entry_scrape_push, "push_entry_to_scrape", fake_push)

    pushed_count = asyncio.run(
        import_service._auto_upload_touched_universities_for_scrape(
            None, None, None, {"uni-a", "uni-b"}
        )
    )
    assert pushed_count == 1
    assert pushed_calls == [("uni-a", 1)]


def test_auto_upload_one_failure_does_not_block_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import course_entry_scrape_push

    entry_fields = CourseEntryFields.model_validate(
        {
            "course_details": {
                "course_name": "MBA",
                "degree_level": "Postgraduate",
                "duration": "1 year",
                "intakes": ["Sept 2026"],
                "study_mode": "Full-time",
                "campus": "Main",
            },
            "entry_requirements": {"academic": "2:2"},
            "fees": {"tuition_annual_gbp": 20000},
            "accommodation": {},
            "important_dates": {},
            "enrolment": {},
        }
    )
    entries = [
        CourseEntry(
            id=1,
            master_university_id="uni-a",
            course_name="MBA",
            degree_level="Postgraduate",
            fields=entry_fields,
            created_at=datetime(2026, 10, 7),
            updated_at=datetime(2026, 10, 7),
        ),
        CourseEntry(
            id=2,
            master_university_id="uni-a",
            course_name="MSc",
            degree_level="Postgraduate",
            fields=entry_fields,
            created_at=datetime(2026, 10, 7),
            updated_at=datetime(2026, 10, 7),
        ),
    ]

    async def fake_list_needing_push(engine, master_university_id):
        return entries

    async def fake_push(engine, settings, redis, master_university_id, entry_id):
        if entry_id == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(import_service, "list_entries_needing_scrape_push", fake_list_needing_push)
    monkeypatch.setattr(course_entry_scrape_push, "push_entry_to_scrape", fake_push)

    pushed_count = asyncio.run(
        import_service._auto_upload_touched_universities_for_scrape(None, None, None, {"uni-a"})
    )
    assert pushed_count == 1  # entry 2 still succeeded despite entry 1's failure
