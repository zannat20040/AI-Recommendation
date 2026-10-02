"""Route tests for the course-PDF CRUD endpoints — services mocked."""

import asyncio
import copy
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.admin_auth import create_session, hash_password
from app.core.config import get_settings
from app.main import app
from app.services.course_entries import (
    CourseEntry,
    CourseEntryFields,
    CourseEntryNotFoundError,
    CoursePdfSummary,
    compute_course_fill_percentage,
    compute_course_fill_status,
    compute_university_course_pdf_status,
)
from app.services.universities import UniversityNotFoundError
from tests.conftest import ADMIN_AUTH_HEADERS


def _fields_payload() -> dict:
    return {
        "course_details": {
            "course_name": "MBA",
            "degree_level": "MBA",
            "duration": "1 year full-time",
            "intakes": ["September 2026"],
            "study_mode": "Full-time",
            "campus": "Uxbridge Campus, London",
        },
        "entry_requirements": {
            "academic": "2:2",
            "english_test_type": "IELTS",
            "english_min_score": 6.5,
            "english_notes": None,
            "country_specific_requirements": None,
            "required_documents": ["Transcript"],
            "additional_requirements": None,
        },
        "fees": {"tuition_annual_gbp": 24500, "deposit_amount_gbp": 4000, "deposit_notes": None},
        "scholarships": [],
        "accommodation": {"university_accommodation": None, "private_accommodation": None},
        "important_dates": {
            "application_deadline": None,
            "scholarship_deadline": None,
            "deposit_deadline": None,
            "cas_deadline": None,
        },
        "enrolment": {
            "induction_date": None,
            "course_start_date": None,
            "latest_arrival_date": None,
        },
    }


def _entry(
    entry_id: int = 1,
    university_id: str = "uni-x",
    fields: CourseEntryFields | None = None,
) -> CourseEntry:
    return CourseEntry(
        id=entry_id,
        master_university_id=university_id,
        course_name="MBA",
        degree_level="MBA",
        fields=fields or CourseEntryFields.model_validate(_fields_payload()),
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 20),
    )


_BARE_MINIMUM_FIELDS = {
    "course_details": {
        "course_name": "MBA",
        "degree_level": "Postgraduate",
        "duration": "",
        "intakes": ["Not specified"],
        "study_mode": "",
        "campus": "",
        "programme_period": "",
    },
    "entry_requirements": {"academic": "", "required_documents": []},
    "fees": {"tuition_annual_gbp": 0},
    "scholarships": [],
    "accommodation": {},
    "important_dates": {},
    "enrolment": {},
}


def _fields_with(**overrides: dict) -> CourseEntryFields:
    """Starts from a bare-minimum (0%-filled) CourseEntryFields and
    deep-merges the given section overrides -- e.g.
    _fields_with(course_details={"duration": "1 year"})."""
    payload = copy.deepcopy(_BARE_MINIMUM_FIELDS)
    for section, values in overrides.items():
        payload[section].update(values)
    return CourseEntryFields.model_validate(payload)


_FULLY_FILLED_FIELDS = {
    "course_details": {
        "course_name": "MBA",
        "degree_level": "Postgraduate",
        "duration": "1 year",
        "intakes": ["September 2026"],
        "study_mode": "Full-time",
        "campus": "Main Campus",
        "programme_period": "Postgraduate Programmes 2026-27",
    },
    "entry_requirements": {
        "academic": "2:2 or above",
        "english_test_type": "IELTS",
        "english_min_score": 6.5,
        "english_notes": "No band below 6.0",
        "country_specific_requirements": "Some requirement",
        "required_documents": ["Passport"],
        "additional_requirements": "Extra",
    },
    "fees": {"tuition_annual_gbp": 24500, "deposit_amount_gbp": 500, "deposit_notes": "Refundable"},
    "scholarships": [{"name": "Merit", "eligibility": "Top 10%", "amount": "1000 GBP"}],
    "accommodation": {
        "university_accommodation": "Guaranteed",
        "private_accommodation": "Available",
    },
    "important_dates": {
        "application_deadline": "2026-12-01",
        "scholarship_deadline": "2026-12-01",
        "deposit_deadline": "2026-12-01",
        "cas_deadline": "2026-12-01",
    },
    "enrolment": {
        "induction_date": "2027-01-10",
        "course_start_date": "2027-01-15",
        "latest_arrival_date": "2027-01-12",
    },
}


def _fully_filled_fields() -> CourseEntryFields:
    return CourseEntryFields.model_validate(_FULLY_FILLED_FIELDS)


# ── Course-level fill percentage/status (compute_course_fill_percentage /
# compute_course_fill_status) -- design finalized 2026-09-27: literally
# EVERY field except course_name/degree_level (identity, always present)
# counts now, including scholarships/deposit/accommodation/every
# deadline-date field/country-specific requirements/required documents/
# additional requirements/programme_period -- an earlier, narrower
# version that excluded those was tried and explicitly rejected. ──


def test_compute_course_fill_percentage_bare_minimum_is_zero() -> None:
    fields = CourseEntryFields.model_validate(_BARE_MINIMUM_FIELDS)
    assert compute_course_fill_percentage(fields) == 0
    assert compute_course_fill_status(fields) == "not_filled"


def test_compute_course_fill_percentage_everything_filled_is_complete() -> None:
    fields = _fully_filled_fields()
    assert compute_course_fill_percentage(fields) == 100
    assert compute_course_fill_status(fields) == "complete"


def test_compute_course_fill_percentage_blank_programme_period_is_not_complete() -> None:
    """programme_period counts now (reversed 2026-09-27) -- leaving it
    blank must keep a course at "partial", not "complete", even with
    literally everything else filled in."""
    payload = copy.deepcopy(_FULLY_FILLED_FIELDS)
    payload["course_details"]["programme_period"] = ""
    fields = CourseEntryFields.model_validate(payload)
    assert compute_course_fill_percentage(fields) < 100
    assert compute_course_fill_status(fields) == "partial"


def test_compute_course_fill_percentage_partial_is_between() -> None:
    fields = _fields_with(course_details={"duration": "1 year", "study_mode": "Full-time"})
    pct = compute_course_fill_percentage(fields)
    assert 0 < pct < 100
    assert compute_course_fill_status(fields) == "partial"


def test_compute_course_fill_percentage_no_scholarship_is_not_complete() -> None:
    """An empty scholarships list -- a real, common state (many courses
    genuinely have none) -- still counts as "missing" for completeness
    purposes now: "complete" is a claim that every field was reviewed,
    not just that the ones with real data happen to be filled in. This
    is a deliberate, confirmed tradeoff, not an oversight."""
    payload = copy.deepcopy(_FULLY_FILLED_FIELDS)
    payload["scholarships"] = []
    fields = CourseEntryFields.model_validate(payload)
    assert compute_course_fill_percentage(fields) < 100
    assert compute_course_fill_status(fields) == "partial"


def test_compute_course_fill_percentage_confirmed_no_scholarship_counts_as_filled() -> None:
    """no_scholarship=True is the explicit "reviewed, genuinely none"
    marker (real feature request, 2026-09-27) -- distinct from an empty
    list left that way by default, it DOES satisfy completeness."""
    payload = copy.deepcopy(_FULLY_FILLED_FIELDS)
    payload["scholarships"] = []
    payload["no_scholarship"] = True
    fields = CourseEntryFields.model_validate(payload)
    assert compute_course_fill_percentage(fields) == 100
    assert compute_course_fill_status(fields) == "complete"


def test_compute_course_fill_percentage_missing_deposit_amount_is_not_complete() -> None:
    """deposit_amount_gbp is int | None -- None ("never entered") is
    treated as missing even though a real, confirmed deposit of exactly
    0 is a valid, filled value (see _fees_filled's own None check)."""
    payload = copy.deepcopy(_FULLY_FILLED_FIELDS)
    payload["fees"]["deposit_amount_gbp"] = None
    fields = CourseEntryFields.model_validate(payload)
    assert compute_course_fill_status(fields) == "partial"


def test_compute_course_fill_percentage_confirmed_zero_deposit_counts_as_filled() -> None:
    payload = copy.deepcopy(_FULLY_FILLED_FIELDS)
    payload["fees"]["deposit_amount_gbp"] = 0
    fields = CourseEntryFields.model_validate(payload)
    assert compute_course_fill_status(fields) == "complete"


def test_compute_course_fill_percentage_zero_tuition_is_unfilled() -> None:
    """0 is build_fields'/merge's own "no data" sentinel, never a real
    fact -- a course with a real fee of exactly 0 is indistinguishable
    from one with no fee data at all, by design."""
    fields = _fields_with(fees={"tuition_annual_gbp": 0})
    assert compute_course_fill_percentage(fields) == 0


# ── University-level status (compute_university_course_pdf_status) --
# fully automatic, never a manual override. ──


def test_compute_university_status_no_courses_is_pending() -> None:
    assert compute_university_course_pdf_status([]) == "pending"


def test_compute_university_status_any_unfilled_course_is_pending() -> None:
    complete = _fully_filled_fields()
    unfilled = CourseEntryFields.model_validate(_BARE_MINIMUM_FIELDS)
    entries = [_entry(1, fields=complete), _entry(2, fields=unfilled)]
    # Even with one course fully complete, a single 0%-course anywhere
    # forces the whole university back to pending -- adding a new,
    # not-yet-filled-in CRM course must always revert status downward.
    assert compute_university_course_pdf_status(entries) == "pending"


def test_compute_university_status_all_complete_is_complete() -> None:
    complete = _fully_filled_fields()
    entries = [_entry(1, fields=complete), _entry(2, fields=complete)]
    assert compute_university_course_pdf_status(entries) == "complete"


def test_compute_university_status_partial_but_no_zero_course_is_partially_complete() -> None:
    partial = _fields_with(course_details={"duration": "1 year"})
    entries = [_entry(1, fields=partial)]
    assert compute_university_course_pdf_status(entries) == "partially_complete"


# ── badge (New/Updated) -- computed live from last_downloaded_at vs
# updated_at, never a separately stored flag. ──


def test_badge_is_new_when_never_downloaded() -> None:
    entry = CourseEntry(
        id=1,
        master_university_id="uni-x",
        course_name="MBA",
        degree_level="MBA",
        fields=CourseEntryFields.model_validate(_fields_payload()),
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 20),
        last_downloaded_at=None,
    )
    assert entry.badge == "new"


def test_badge_is_updated_when_edited_after_download() -> None:
    entry = CourseEntry(
        id=1,
        master_university_id="uni-x",
        course_name="MBA",
        degree_level="MBA",
        fields=CourseEntryFields.model_validate(_fields_payload()),
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 25),
        last_downloaded_at=datetime(2026, 8, 21),
    )
    assert entry.badge == "updated"


def test_badge_is_none_when_downloaded_after_last_edit() -> None:
    entry = CourseEntry(
        id=1,
        master_university_id="uni-x",
        course_name="MBA",
        degree_level="MBA",
        fields=CourseEntryFields.model_validate(_fields_payload()),
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 20),
        last_downloaded_at=datetime(2026, 8, 25),
    )
    assert entry.badge is None


def test_create_course_entry_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["university_id"] = university_id
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=_fields_payload())

    assert response.status_code == 201
    assert response.json()["course_name"] == "MBA"
    assert captured["university_id"] == "uni-x"


def test_create_course_entry_accepts_programme_period(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    payload = _fields_payload()
    payload["course_details"]["programme_period"] = "Postgraduate Programmes 2026-27"

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 201
    fields = captured["fields"]
    assert isinstance(fields, CourseEntryFields)
    assert fields.course_details.programme_period == "Postgraduate Programmes 2026-27"


def test_create_course_entry_defaults_programme_period_when_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real course entries created before this field existed send no
    programme_period at all -- must not 422, must default to ""."""
    captured: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        captured["fields"] = fields
        return _entry()

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    payload = _fields_payload()
    assert "programme_period" not in payload["course_details"]

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 201
    fields = captured["fields"]
    assert isinstance(fields, CourseEntryFields)
    assert fields.course_details.programme_period == ""


def test_create_course_entry_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_create(*args: object) -> CourseEntry:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/course-entries", json=_fields_payload())

    assert response.status_code == 404


def test_create_course_entry_rejects_invalid_fields() -> None:
    payload = _fields_payload()
    payload["fees"]["tuition_annual_gbp"] = -100  # ge=0 violation, real Pydantic validation

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=payload)

    assert response.status_code == 422


def test_create_course_entry_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_create(
        engine: object, university_id: str, fields: CourseEntryFields
    ) -> CourseEntry:
        return _entry(university_id=university_id)

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["user_id"] = user_id
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/course-entries", json=_fields_payload())

    assert response.status_code == 201
    assert logged["action"] == "course_entry_created"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "MBA"  # _entry()'s course_name


def test_create_course_entry_failure_does_not_log_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged = {"called": False}

    async def fake_create(*args: object) -> CourseEntry:
        raise UniversityNotFoundError("uni-missing")

    async def fake_log_action(*args: object, **kwargs: object) -> None:
        logged["called"] = True

    monkeypatch.setattr("app.services.course_entries.create_course_entry", fake_create)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/course-entries", json=_fields_payload())

    assert response.status_code == 404
    assert logged["called"] is False


def test_list_course_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object, university_id: str) -> list[CourseEntry]:
        return [_entry(1), _entry(2)]

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries")

    assert response.status_code == 200
    assert len(response.json()) == 2


def test_update_course_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(
        engine: object, university_id: str, entry_id: int, fields: CourseEntryFields
    ) -> CourseEntry:
        assert entry_id == 1
        return _entry(1)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200


def test_update_course_entry_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_update(
        engine: object, university_id: str, entry_id: int, fields: CourseEntryFields
    ) -> CourseEntry:
        return _entry(entry_id, university_id)

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert logged["action"] == "course_entry_updated"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "MBA"


def test_update_unknown_course_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(*args: object) -> CourseEntry:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/99", json=_fields_payload())

    assert response.status_code == 404


# ── edit-triggered auto-sync of an already-pushed PDF (2026-09-27) --
# manual "Add course" and a course never pushed at all are untouched;
# only a course that already has pushed_pdf_source_id set auto-syncs. ──


def _pushed_entry(entry_id: int = 1, university_id: str = "uni-x") -> CourseEntry:
    return _entry(entry_id, university_id).model_copy(update={"pushed_pdf_source_id": "pdf-abc123"})


def test_update_never_pushed_course_does_not_touch_the_scrape_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pushed_pdf_source_id is None (never pushed) -- editing it must not
    call replace_pdf_content or touch the scrape lock at all."""
    called = {"replace": False}

    async def fake_update(engine, university_id, entry_id, fields):
        return _entry(entry_id, university_id)  # pushed_pdf_source_id defaults to None

    async def fake_replace(*args, **kwargs):
        called["replace"] = True

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.pdf_sources.replace_pdf_content", fake_replace)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert called["replace"] is False


def test_update_pushed_course_replaces_content_and_enqueues_a_selective_scrape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_update(engine, university_id, entry_id, fields):
        return _pushed_entry(entry_id, university_id)

    async def fake_get_name(engine, university_id):
        return "Brunel University London"

    async def fake_replace(engine, university_id, pdf_id, filename, data):
        captured["replace_args"] = (university_id, pdf_id)
        return object()  # any non-None return means "was active, replaced"

    async def fake_acquire(redis, university_id, task_id, kind="scrape"):
        captured["acquired_for"] = university_id
        return True

    def fake_apply_async(args, kwargs, task_id):
        captured["scrape_args"] = args
        captured["scrape_kwargs"] = kwargs

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_get_name)
    monkeypatch.setattr("app.services.pdf_sources.replace_pdf_content", fake_replace)
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr(
        "app.api.routes.course_entries.scrape_university.apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert captured["replace_args"] == ("uni-x", "pdf-abc123")
    assert captured["acquired_for"] == "uni-x"
    assert captured["scrape_args"] == ["uni-x"]
    # selective: only this ONE pdf, never a full-university scrape --
    # isolated from every other PDF so it can't reintroduce the
    # multi-PDF-averaging problem a batch scrape has.
    assert captured["scrape_kwargs"] == {"url_ids": None, "pdf_ids": ["pdf-abc123"]}


def test_update_pushed_course_manually_removed_pdf_does_not_scrape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """replace_pdf_content returning None means the PDF was manually
    removed -- a manual removal must never be silently undone by an
    unrelated course edit."""
    called = {"scrape": False}

    async def fake_update(engine, university_id, entry_id, fields):
        return _pushed_entry(entry_id, university_id)

    async def fake_get_name(engine, university_id):
        return "Brunel University London"

    async def fake_replace(*args, **kwargs):
        return None  # not active -- was removed

    def fake_apply_async(*args, **kwargs):
        called["scrape"] = True

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_get_name)
    monkeypatch.setattr("app.services.pdf_sources.replace_pdf_content", fake_replace)
    monkeypatch.setattr(
        "app.api.routes.course_entries.scrape_university.apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert called["scrape"] is False


def test_update_pushed_course_skips_scrape_when_lock_is_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another scrape already running for this university -- the edit
    still succeeds, this course's fresh content just isn't scraped THIS
    instant; the next scrape (manual or a later edit) picks it up."""
    called = {"scrape": False}

    async def fake_update(engine, university_id, entry_id, fields):
        return _pushed_entry(entry_id, university_id)

    async def fake_get_name(engine, university_id):
        return "Brunel University London"

    async def fake_replace(*args, **kwargs):
        return object()

    async def fake_acquire(*args, **kwargs):
        return False  # already held by another in-flight scrape

    def fake_apply_async(*args, **kwargs):
        called["scrape"] = True

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_get_name)
    monkeypatch.setattr("app.services.pdf_sources.replace_pdf_content", fake_replace)
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr(
        "app.api.routes.course_entries.scrape_university.apply_async", fake_apply_async
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200
    assert called["scrape"] is False


def test_update_pushed_course_auto_sync_failure_does_not_fail_the_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real exception anywhere in the auto-sync side effect (e.g. the
    scrape pipeline briefly unavailable) must never surface as a failed
    course edit -- the course's own data is already safely saved."""

    async def fake_update(engine, university_id, entry_id, fields):
        return _pushed_entry(entry_id, university_id)

    async def fake_get_name(engine, university_id):
        raise RuntimeError("transient failure")

    monkeypatch.setattr("app.services.course_entries.update_course_entry", fake_update)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_get_name)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/course-entries/1", json=_fields_payload())

    assert response.status_code == 200


def test_delete_course_entry_is_a_real_hard_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """No status column exists on this table at all -- delete really removes
    the row, confirmed design (no Pinecone/chunk involvement to flag)."""
    called = {}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id=entry_id, university_id=university_id)

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> None:
        called["entry_id"] = entry_id

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 200
    assert response.json() == {"pdf_source_flagged": False}
    assert called["entry_id"] == 1


def test_delete_course_entry_flags_pushed_pdf_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """A course entry whose PDF was pushed to the scrape pipeline
    (pushed_pdf_source_id set) must have that university_pdf_sources row
    flagged removed too -- otherwise a deleted course leaves stale content
    live in Pinecone forever."""
    flagged = {}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        entry = _entry(entry_id=entry_id, university_id=university_id)
        return entry.model_copy(update={"pushed_pdf_source_id": "pdf-abc123"})

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> str | None:
        return "pdf-abc123"

    async def fake_flag_removed(engine, settings, redis, university_id, pdf_id) -> None:
        flagged["university_id"] = university_id
        flagged["pdf_id"] = pdf_id

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)
    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag_removed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 200
    assert response.json() == {"pdf_source_flagged": True}
    assert flagged == {"university_id": "uni-x", "pdf_id": "pdf-abc123"}


def test_delete_course_entry_without_pushed_pdf_skips_flag_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The common case (never pushed to the scrape pipeline) must not call
    flag_pdf_removed at all -- confirms the cascade is conditional, not
    unconditional."""
    called = {"flag": False}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id=entry_id, university_id=university_id)

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> str | None:
        return None

    async def fake_flag_removed(*args, **kwargs) -> None:
        called["flag"] = True

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)
    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag_removed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 200
    assert response.json() == {"pdf_source_flagged": False}
    assert called["flag"] is False


def test_delete_course_entry_ignores_already_removed_pdf_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """flag_pdf_removed raising PdfNotFoundError (already removed some
    other way) must not fail the course-entry delete itself."""
    from app.services.pdf_sources import PdfNotFoundError

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        entry = _entry(entry_id=entry_id, university_id=university_id)
        return entry.model_copy(update={"pushed_pdf_source_id": "pdf-already-gone"})

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> str | None:
        return "pdf-already-gone"

    async def fake_flag_removed(engine, settings, redis, university_id, pdf_id) -> None:
        raise PdfNotFoundError(pdf_id)

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)
    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", fake_flag_removed)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 200
    # Already gone some other way -- never actually flagged just now.
    assert response.json() == {"pdf_source_flagged": False}


def test_delete_course_entry_logs_activity_with_course_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delete doesn't return the deleted row, so the route must fetch the
    name BEFORE deleting -- confirms that fetch actually feeds the log."""
    logged: dict[str, object] = {}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id=entry_id, university_id=university_id)

    async def fake_delete(engine: object, university_id: str, entry_id: int) -> None:
        pass

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/1")

    assert response.status_code == 200
    assert logged["action"] == "course_entry_deleted"
    assert logged["detail"] == "MBA"  # the fetched entry's course_name


def test_delete_unknown_course_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_delete(*args: object) -> None:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.delete_course_entry", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/universities/uni-x/course-entries/99")

    assert response.status_code == 404


def test_download_course_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    marked: dict[str, object] = {}

    async def fake_get(engine: object, university_id: str, entry_id: int) -> CourseEntry:
        return _entry(entry_id)

    async def fake_name(engine: object, university_id: str) -> str:
        return "Brunel University London"

    async def fake_mark_downloaded(engine: object, university_id: str, entry_id: int) -> None:
        marked["university_id"] = university_id
        marked["entry_id"] = entry_id

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_name)
    monkeypatch.setattr("app.services.course_entries.mark_course_downloaded", fake_mark_downloaded)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/1/pdf")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert "MBA September 2026.pdf" in response.headers["content-disposition"]
    # Downloading THIS course's PDF clears its own New/Updated badge.
    assert marked == {"university_id": "uni-x", "entry_id": 1}


def test_download_course_pdf_unknown_entry_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(*args: object) -> CourseEntry:
        raise CourseEntryNotFoundError(99)

    monkeypatch.setattr("app.services.course_entries.get_course_entry", fake_get)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/99/pdf")

    assert response.status_code == 404


def test_download_courses_zip(monkeypatch: pytest.MonkeyPatch) -> None:
    marked: dict[str, object] = {}

    async def fake_list(engine: object, university_id: str) -> list[CourseEntry]:
        return [_entry(1), _entry(2)]

    async def fake_name(engine: object, university_id: str) -> str:
        return "Brunel University London"

    async def fake_mark_bulk(engine: object, university_id: str) -> None:
        marked["university_id"] = university_id

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)
    monkeypatch.setattr("app.services.course_entries.get_university_name", fake_name)
    monkeypatch.setattr("app.services.course_entries.mark_courses_downloaded_bulk", fake_mark_bulk)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/course-entries/zip")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "Brunel University London.zip" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"  # real zip magic bytes
    # Whole-ZIP download clears the badge on every course it bundled.
    assert marked == {"university_id": "uni-x"}


def test_download_courses_zip_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_list(*args: object) -> list[CourseEntry]:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.list_course_entries", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-missing/course-entries/zip")

    assert response.status_code == 404


# ── auth gating: shares universities.py's real per-user RBAC (app.core.admin_auth) ──


@pytest.mark.enforce_admin_auth
def test_list_course_entries_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/universities/uni-x/course-entries")
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_delete_course_entry_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.delete("/universities/uni-x/course-entries/1")
    assert response.status_code == 401


# ── the university picker (GET /course-entries, no {university_id}) ──


def test_picker_lists_universities(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object) -> list[dict]:
        return [
            {
                "master_university_id": "uni-a",
                "university_name": "A University",
                "course_pdf_status": "pending",
                "course_pdf_downloaded": False,
                "course_entry_count": 0,
                "new_course_count": 0,
            },
            {
                "master_university_id": "uni-b",
                "university_name": "B University",
                "course_pdf_status": "complete",
                "course_pdf_downloaded": True,
                "course_entry_count": 4,
                "new_course_count": 1,
            },
        ]

    monkeypatch.setattr("app.services.course_entries.list_universities_for_picker", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/course-entries")

    assert response.status_code == 200
    assert response.json() == [
        {
            "master_university_id": "uni-a",
            "university_name": "A University",
            "course_pdf_status": "pending",
            "course_pdf_downloaded": False,
            "course_entry_count": 0,
            "new_course_count": 0,
        },
        {
            "master_university_id": "uni-b",
            "university_name": "B University",
            "course_pdf_status": "complete",
            "course_pdf_downloaded": True,
            "course_entry_count": 4,
            "new_course_count": 1,
        },
    ]


# ── Downloaded tracking marker (status itself is fully automatic now --
# no manual "completed" override, see compute_university_course_pdf_status) ──


def test_set_downloaded_returns_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_downloaded(
        engine: object, university_id: str, downloaded: bool
    ) -> CoursePdfSummary:
        assert university_id == "uni-x"
        assert downloaded is True
        return CoursePdfSummary(status="complete", downloaded=True)

    monkeypatch.setattr("app.services.course_entries.set_downloaded", fake_set_downloaded)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-x/course-entries/downloaded", json={"downloaded": True}
        )

    assert response.status_code == 200
    assert response.json() == {"status": "complete", "downloaded": True}


def test_set_downloaded_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_set_downloaded(*args: object) -> CoursePdfSummary:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.course_entries.set_downloaded", fake_set_downloaded)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-missing/course-entries/downloaded", json={"downloaded": True}
        )

    assert response.status_code == 404


@pytest.mark.enforce_admin_auth
def test_picker_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/course-entries")
    assert response.status_code == 401


# ── real permission isolation: universities:read/write alone must NOT be
# enough to reach course_entries.py's routes anymore -- this is the whole
# point of splitting course_entries:read/write off as its own key. ──


def _create_restricted_role_session(role_id: str, grants: list[str]) -> tuple[str, str]:
    """Real role + real user + real session (create_session, same as
    test_files.py's own test_upload_rejects_a_role_without_files_write) --
    proves require_permission's actual DB lookup, not just a mocked
    dependency override."""
    email = f"{role_id}-{uuid4().hex[:8]}@example.com"

    async def setup() -> str:
        engine = create_async_engine(get_settings().database_url)
        redis = Redis.from_url(get_settings().redis_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO admin_roles (role_id, display_name) VALUES (:r, :r)"),
                    {"r": role_id},
                )
                for grant in grants:
                    await conn.execute(
                        text(
                            "INSERT INTO admin_role_permissions (role_id, permission_key) "
                            "VALUES (:r, :g)"
                        ),
                        {"r": role_id, "g": grant},
                    )
                user_id = f"usr-{uuid4().hex[:12]}"
                await conn.execute(
                    text(
                        "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                        "VALUES (:uid, :email, :hash, :role)"
                    ),
                    {
                        "uid": user_id,
                        "email": email,
                        "hash": hash_password("a-real-password-123"),
                        "role": role_id,
                    },
                )
            return await create_session(redis, user_id)
        finally:
            await engine.dispose()
            await redis.aclose()

    return asyncio.run(setup()), email


def _cleanup_restricted_role(role_id: str, email: str) -> None:
    async def cleanup() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM admin_users WHERE email = :e"), {"e": email})
                await conn.execute(
                    text("DELETE FROM admin_role_permissions WHERE role_id = :r"), {"r": role_id}
                )
                await conn.execute(
                    text("DELETE FROM admin_roles WHERE role_id = :r"), {"r": role_id}
                )
        finally:
            await engine.dispose()

    asyncio.run(cleanup())


@pytest.mark.enforce_admin_auth
def test_universities_read_write_alone_cannot_reach_course_entries_routes() -> None:
    """The real isolation proof: a role with the OLD universities:read/
    write grants (what course_entries.py used before the split) but
    neither course_entries:read nor course_entries:write must now get a
    real 403 -- confirms the permission split actually took effect, not
    just that some permission is required."""
    role_id = f"unis-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(
        role_id, ["universities:read", "universities:write"]
    )
    try:
        with TestClient(app) as client:
            list_response = client.get(
                "/universities/uni-x/course-entries", headers={"X-Admin-Session": token}
            )
            picker_response = client.get("/course-entries", headers={"X-Admin-Session": token})
        assert list_response.status_code == 403
        assert picker_response.status_code == 403
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_course_entries_read_grants_access_without_universities_read() -> None:
    """The other half of the same proof: course_entries:read ALONE (no
    universities:read/write at all) is sufficient -- a future narrow
    data-entry role genuinely doesn't need broader university access."""
    role_id = f"course-entries-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(role_id, ["course_entries:read"])
    try:
        with TestClient(app) as client:
            response = client.get("/course-entries", headers={"X-Admin-Session": token})
        assert response.status_code == 200
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_course_entries_write_alone_cannot_delete() -> None:
    """course_entries:write must NOT be enough to delete -- :delete (2026-10)
    is a real, deliberately separate, narrower key so a future data-entry
    role can manage course data without ever getting delete access, even if
    :write is granted to it."""
    role_id = f"write-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(
        role_id, ["course_entries:read", "course_entries:write"]
    )
    try:
        with TestClient(app) as client:
            response = client.delete(
                "/universities/uni-x/course-entries/1", headers={"X-Admin-Session": token}
            )
        assert response.status_code == 403
    finally:
        _cleanup_restricted_role(role_id, email)


@pytest.mark.enforce_admin_auth
def test_course_entries_delete_grants_access_to_delete_route() -> None:
    """The other half: course_entries:delete alone is genuinely sufficient to
    reach the delete route -- a real 404 for an unknown entry (no
    monkeypatching here, a real DB lookup) proves the permission dependency
    passed and the route body itself ran, not just that no 403 happened."""
    role_id = f"delete-only-{uuid4().hex[:8]}"
    token, email = _create_restricted_role_session(role_id, ["course_entries:delete"])
    try:
        with TestClient(app) as client:
            response = client.delete(
                "/universities/uni-missing/course-entries/999999",
                headers={"X-Admin-Session": token},
            )
        assert response.status_code == 404
    finally:
        _cleanup_restricted_role(role_id, email)
