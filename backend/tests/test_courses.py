"""Unit + route tests for the intake-based course catalog (services mocked).

Real-Postgres behavior (uniqueness, history, reactivation) is covered by
tests/test_courses_smoke.py.
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import courses as courses_service
from app.services.courses import (
    Course,
    CourseAlreadyExistsError,
    CourseNotFoundError,
    CoursePage,
    CourseSummary,
    Intake,
    IntakeAlreadyExistsError,
    IntakeData,
    IntakeNotFoundError,
    ReactivationNeedsFreshDataError,
    build_identity_key,
    campus_compatible,
    compute_data_diff,
    compute_intake_fill_percentage,
    month_label,
)
from app.services.universities import UniversityNotFoundError
from tests.conftest import ADMIN_AUTH_HEADERS

_NOW = datetime(2026, 12, 5, 12, 0, 0)


def _course(course_id: int = 1, university_id: str = "uni-x") -> Course:
    return Course(
        id=course_id,
        master_university_id=university_id,
        course_name="MSc Accounting and Finance",
        degree_level="MSc",
        campus="London",
        study_mode="Full-time",
        duration="1 year",
        ai_created=False,
        needs_review=False,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _intake(intake_id: int = 5, course_id: int = 1, **overrides: object) -> Intake:
    values: dict[str, object] = {
        "id": intake_id,
        "course_id": course_id,
        "intake_month": 10,
        "intake_year": 2027,
        "status": "active",
        "inactive_reason": None,
        "inactive_at": None,
        "data": IntakeData(),
        "field_provenance": {},
        "pushed_pdf_source_id": None,
        "pushed_at": None,
        "last_refreshed_at": None,
        "last_refresh_state": None,
        "last_refresh_error": None,
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    values.update(overrides)
    return Intake(**values)  # type: ignore[arg-type]


# ── identity ──────────────────────────────────────────────────────────


def test_identity_key_ignores_case_spacing_punctuation_and_ampersand() -> None:
    a = build_identity_key("MSc Accounting & Finance", "MSc", "London", "Full-time")
    b = build_identity_key("  msc  accounting AND finance ", "MSC", "london", "full time")
    assert a == b


def test_identity_key_separates_study_mode_but_not_wording() -> None:
    base = build_identity_key("Global MBA", "MBA", "Dundee", "Full-time")
    assert base != build_identity_key("Global MBA", "MBA", "Dundee", "Part-time")
    # the same mode worded differently is the same course
    assert base == build_identity_key("Global MBA", "Master", "London", "Full-time, 2 days a week")


def test_identity_key_survives_the_rewordings_seen_in_real_runs() -> None:
    a = build_identity_key(
        "BA (Hons) Business Management — 1-Year Top-Up", "Undergraduate", "x", "Full-time"
    )
    b = build_identity_key("BA Business Management, Top-Up", "BA", "y", "full time")
    assert a == b
    # an accelerated course is still not the standard one
    assert a != build_identity_key("BA (Hons) Business Management", "BA", "x", "Full-time")
    assert build_identity_key("BA Business Management Accelerated", "BA", "x", "Full-time") == (
        build_identity_key(
            "BA (Hons) Business Management — 2-Year Accelerated", "BA", "x", "Full-time"
        )
    )


def test_campus_compatibility() -> None:
    assert campus_compatible("7 Bedford Square, London", "7 Bedford Square in central London")
    assert campus_compatible("London", "7 Bedford Square, central London")
    assert campus_compatible("", "Dundee")
    assert not campus_compatible("Birmingham", "London")
    # two different London campuses stay apart
    assert not campus_compatible("Greenwich, London", "7 Bedford Square, London")


def test_month_label() -> None:
    assert month_label(1, 2027) == "January 2027"
    assert month_label(10, 2027) == "October 2027"


# ── fill percentage / diff ────────────────────────────────────────────


def test_fill_percentage_empty_is_zero_and_full_is_hundred() -> None:
    assert compute_intake_fill_percentage(IntakeData()) == 0
    full = IntakeData(
        academic_requirement="2:2",
        english_requirement="IELTS 6.0",
        country_specific_requirement="x",
        required_documents=["Passport"],
        additional_requirements="y",
        fees="GBP 12,000",
        no_scholarship=True,
        university_accommodation="a",
        private_accommodation="b",
        key_dates="Applications close on 1 January 2027.",
    )
    assert compute_intake_fill_percentage(full) == 100


def test_fill_percentage_counts_key_dates_but_blank_string_does_not() -> None:
    assert compute_intake_fill_percentage(IntakeData(key_dates="Starts 1 October 2027.")) > 0
    assert compute_intake_fill_percentage(IntakeData(fees="   ")) == 0


def test_diff_lists_only_changed_fields() -> None:
    old = IntakeData(fees="a", academic_requirement="2:2")
    new = IntakeData(fees="b", academic_requirement="2:2")
    assert compute_data_diff(old, new) == {"fees": {"old": "a", "new": "b"}}
    assert compute_data_diff(new, new) == {}


def test_intake_needs_push_is_a_live_timestamp_comparison() -> None:
    assert _intake().needs_push is True  # never pushed
    pushed = datetime(2026, 12, 6)
    assert _intake(pushed_at=pushed, updated_at=datetime(2026, 12, 5)).needs_push is False
    assert _intake(pushed_at=datetime(2026, 12, 4), updated_at=datetime(2026, 12, 5)).needs_push


# ── routes ────────────────────────────────────────────────────────────

_COURSE_BODY = {
    "course_name": "MSc Accounting and Finance",
    "degree_level": "MSc",
    "campus": "London",
    "study_mode": "Full-time",
    "duration": "1 year",
}


def test_list_courses_returns_page(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def fake_list(engine: object, uid: str, **kwargs: object) -> CoursePage:
        seen.update(kwargs)
        summary = CourseSummary(**_course().model_dump(), intake_count=2, active_intake_count=1)
        return CoursePage(items=[summary], total=1)

    monkeypatch.setattr("app.services.courses.list_courses", fake_list)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/courses?q=msc&limit=10&offset=20")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1 and body["items"][0]["intake_count"] == 2
    assert seen == {"q": "msc", "limit": 10, "offset": 20}


def test_list_courses_rejects_oversized_limit() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.get("/universities/uni-x/courses?limit=5000").status_code == 422


def test_create_course_201_and_logs_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: dict[str, object] = {}

    async def fake_create(engine: object, uid: str, payload: object, **kw: object) -> Course:
        return _course(7, uid)

    async def fake_log(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action

    monkeypatch.setattr("app.services.courses.create_course", fake_create)
    monkeypatch.setattr("app.services.activity.log_action", fake_log)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/courses", json=_COURSE_BODY)
    assert response.status_code == 201
    assert response.json()["id"] == 7
    assert logged["action"] == "course_created"


def test_create_course_validates_body() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/courses", json={"course_name": ""})
    assert response.status_code == 422


def test_create_course_unknown_university_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(*args: object, **kwargs: object) -> Course:
        raise UniversityNotFoundError("uni-missing")

    monkeypatch.setattr("app.services.courses.create_course", fake_create)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/courses", json=_COURSE_BODY)
    assert response.status_code == 404


def test_create_course_duplicate_identity_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(*args: object, **kwargs: object) -> Course:
        raise CourseAlreadyExistsError(3)

    monkeypatch.setattr("app.services.courses.create_course", fake_create)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/courses", json=_COURSE_BODY)
    assert response.status_code == 409


def test_get_course_returns_course_and_intakes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(engine: object, uid: str, cid: int) -> Course:
        return _course(cid)

    async def fake_intakes(engine: object, uid: str, cid: int) -> list[Intake]:
        return [_intake()]

    monkeypatch.setattr("app.services.courses.get_course", fake_get)
    monkeypatch.setattr("app.services.courses.list_intakes", fake_intakes)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/courses/1")
    assert response.status_code == 200
    assert response.json()["intakes"][0]["label"] == "October 2027"


def test_get_course_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(engine: object, uid: str, cid: int) -> Course:
        raise CourseNotFoundError(cid)

    monkeypatch.setattr("app.services.courses.get_course", fake_get)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.get("/universities/uni-x/courses/99").status_code == 404


def test_update_course_duplicate_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(*args: object) -> Course:
        raise CourseAlreadyExistsError(2)

    monkeypatch.setattr("app.services.courses.update_course", fake_update)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/courses/1", json=_COURSE_BODY)
    assert response.status_code == 409


def test_create_intake_201_and_duplicate_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok(engine: object, uid: str, cid: int, payload: object, **kw: object) -> Intake:
        return _intake()

    monkeypatch.setattr("app.services.courses.create_intake", ok)
    body = {"intake_month": 10, "intake_year": 2027}
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.post("/universities/uni-x/courses/1/intakes", json=body).status_code == 201

        async def dup(*args: object, **kwargs: object) -> Intake:
            raise IntakeAlreadyExistsError(5)

        monkeypatch.setattr("app.services.courses.create_intake", dup)
        assert client.post("/universities/uni-x/courses/1/intakes", json=body).status_code == 409


@pytest.mark.parametrize("month,year", [(0, 2027), (13, 2027), (5, 1999), (5, 2101)])
def test_create_intake_rejects_out_of_range_dates(month: int, year: int) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/courses/1/intakes",
            json={"intake_month": month, "intake_year": year},
        )
    assert response.status_code == 422


def _patch_lookup(monkeypatch: pytest.MonkeyPatch, intake_course_id: int = 1) -> None:
    async def fake_course(engine: object, uid: str, cid: int) -> Course:
        return _course(cid)

    async def fake_intake(engine: object, iid: int) -> Intake:
        return _intake(iid, intake_course_id)

    monkeypatch.setattr("app.services.courses.get_course", fake_course)
    monkeypatch.setattr("app.services.courses.get_intake", fake_intake)


def test_update_intake_data(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_lookup(monkeypatch)
    seen: dict[str, object] = {}

    async def fake_update(engine: object, iid: int, data: IntakeData, **kw: object) -> Intake:
        seen["fees"] = data.fees
        return _intake(iid, data=data)

    monkeypatch.setattr("app.services.courses.update_intake_data", fake_update)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put(
            "/universities/uni-x/courses/1/intakes/5/data", json={"fees": "GBP 12,000"}
        )
    assert response.status_code == 200
    assert seen["fees"] == "GBP 12,000"


def test_intake_of_another_course_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """An intake id belonging to a different course must never resolve
    through this course's URL."""
    _patch_lookup(monkeypatch, intake_course_id=999)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.put("/universities/uni-x/courses/1/intakes/5/data", json={})
    assert response.status_code == 404


def test_missing_intake_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_course(engine: object, uid: str, cid: int) -> Course:
        return _course(cid)

    async def missing(engine: object, iid: int) -> Intake:
        raise IntakeNotFoundError(iid)

    monkeypatch.setattr("app.services.courses.get_course", fake_course)
    monkeypatch.setattr("app.services.courses.get_intake", missing)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.get("/universities/uni-x/courses/1/intakes/5/history").status_code == 404


def test_status_change_and_stale_reactivation_409(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_lookup(monkeypatch)

    async def fake_status(engine: object, iid: int, status: str, reason: object, **kw: object):
        return _intake(iid, status=status)

    monkeypatch.setattr("app.services.courses.set_intake_status", fake_status)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.put(
            "/universities/uni-x/courses/1/intakes/5/status",
            json={"status": "inactive", "reason": "no longer offered"},
        )
        assert ok.status_code == 200 and ok.json()["status"] == "inactive"

        async def stale(*args: object, **kwargs: object) -> Intake:
            raise ReactivationNeedsFreshDataError()

        monkeypatch.setattr("app.services.courses.set_intake_status", stale)
        bad = client.put(
            "/universities/uni-x/courses/1/intakes/5/status", json={"status": "active"}
        )
        assert bad.status_code == 409


def test_status_rejects_chunk_vocabulary() -> None:
    """'flagged'/'scraped'/'staging' belong to chunks and must never be accepted here."""
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        for bad in ("flagged", "scraped", "staging"):
            response = client.put(
                "/universities/uni-x/courses/1/intakes/5/status", json={"status": bad}
            )
            assert response.status_code == 422


def test_service_module_exposes_no_delete() -> None:
    """Hard delete is a separate Pinecone-first operation; this module must not have one."""
    assert not [n for n in dir(courses_service) if n.startswith(("delete", "purge", "remove"))]


def test_create_intake_accepts_a_term_and_rejects_month_plus_term() -> None:
    from app.services.courses import IntakeCreate

    term = IntakeCreate(intake_term="fall", intake_year=2027)
    assert term.intake_month is None
    for bad in (
        {"intake_month": 9, "intake_term": "fall", "intake_year": 2027},
        {"intake_year": 2027},
        {"intake_term": "autumn", "intake_year": 2027},
    ):
        with pytest.raises(ValueError):
            IntakeCreate(**bad)  # type: ignore[arg-type]


def test_a_term_intake_is_labelled_with_the_term_not_a_month() -> None:
    from app.services.courses import intake_label

    assert intake_label(None, "fall", 2027) == "Fall 2027"
    assert intake_label(10, None, 2027) == "October 2027"


def test_only_current_and_upcoming_periods_are_kept() -> None:
    from datetime import date

    from app.services.courses import only_past_academic_years, period_is_past

    today = date(2026, 12, 11)
    assert period_is_past(None, "fall", 2026, today)  # fall 2026 already started
    assert not period_is_past(None, "winter", 2027, today)
    assert not period_is_past(12, None, 2026, today)  # this month is still current
    assert period_is_past(11, None, 2026, today)
    assert only_past_academic_years("tuition for 2025-2026 is $46,776", today)
    assert not only_past_academic_years("tuition for 2026-27 is $48,000", today)
    assert not only_past_academic_years("tuition for 2025-2026 and 2026-2027", today)
    assert not only_past_academic_years("no years here", today)
