"""intake_push orchestration + the push/status/delete routes (all collaborators mocked).

The ordering guarantees are the point of these tests: re-push replaces content
under the SAME pdf_id (live chunks stay live until cutover), deactivate and
delete flag the PDF source (Pinecone-confirmed) BEFORE Postgres changes.
"""

import asyncio
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services import courses, intake_push, pdf_sources
from app.services.courses import Course, Intake, IntakeData
from tests.conftest import ADMIN_AUTH_HEADERS

_NOW = datetime(2026, 12, 5, 12)


def _course() -> Course:
    return Course(
        id=1,
        master_university_id="uni-x",
        course_name="MBA",
        degree_level="MBA",
        campus="London",
        study_mode="Full-time",
        duration="1 year",
        ai_created=False,
        needs_review=False,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _intake(**over: Any) -> Intake:
    values: dict[str, Any] = {
        "id": 5,
        "course_id": 1,
        "intake_month": 10,
        "intake_year": 2027,
        "status": "active",
        "inactive_reason": None,
        "inactive_at": None,
        "data": IntakeData(fees="GBP 1"),
        "field_provenance": {},
        "pushed_pdf_source_id": None,
        "pushed_at": None,
        "last_refreshed_at": None,
        "last_refresh_state": None,
        "last_refresh_error": None,
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    values.update(over)
    return Intake(**values)


class _Rig:
    """Records every collaborator call, in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, intake: Intake) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.intake = intake
        self.replace_returns_none = False
        self.scrape_state = "enqueued"

        async def get_course(engine: object, uid: str, cid: int) -> Course:
            return _course()

        async def get_intake(engine: object, iid: int) -> Intake:
            return self.intake

        async def list_intakes(engine: object, uid: str, cid: int) -> list[Intake]:
            return [self.intake]

        async def uni_name(engine: object, uid: str) -> str:
            return "Test University"

        async def replace(engine: object, uid: str, pdf_id: str, fn: str, data: bytes) -> Any:
            self.calls.append(("replace", pdf_id))
            if self.replace_returns_none:
                return None
            return pdf_sources.PdfSourceRead(
                pdf_id=pdf_id,
                master_university_id=uid,
                original_filename=fn,
                status="active",
                uploaded_at=_NOW,
            )

        async def save(engine: object, settings: object, uid: str, fn: str, data: bytes) -> Any:
            self.calls.append(("save", fn))
            return pdf_sources.PdfSourceRead(
                pdf_id="pdf-new000000001",
                master_university_id=uid,
                original_filename=fn,
                status="active",
                uploaded_at=_NOW,
            )

        async def set_pushed(engine: object, iid: int, pdf_id: str) -> Intake:
            self.calls.append(("set_pushed", pdf_id))
            return self.intake.model_copy(update={"pushed_pdf_source_id": pdf_id})

        async def enqueue(redis: object, uid: str, pdf_id: str) -> Any:
            self.calls.append(("enqueue", pdf_id))
            return (self.scrape_state, "task-1" if self.scrape_state == "enqueued" else None)

        async def flag(engine: object, settings: object, redis: object, uid: str, pdf_id: str):
            self.calls.append(("flag", pdf_id))

        async def set_status(engine: object, iid: int, status: str, reason: Any, **kw: Any):
            self.calls.append(("set_status", status))
            return self.intake.model_copy(update={"status": status})

        monkeypatch.setattr("app.services.courses.get_course", get_course)
        monkeypatch.setattr("app.services.courses.get_intake", get_intake)
        monkeypatch.setattr("app.services.courses.list_intakes", list_intakes)
        monkeypatch.setattr("app.services.courses.set_intake_pushed", set_pushed)
        monkeypatch.setattr("app.services.courses.set_intake_status", set_status)
        monkeypatch.setattr("app.services.intake_push._university_name", uni_name)
        monkeypatch.setattr("app.services.intake_push._enqueue_scrape", enqueue)
        monkeypatch.setattr("app.services.pdf_sources.replace_pdf_content", replace)
        monkeypatch.setattr("app.services.pdf_sources.save_pdf", save)
        monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", flag)

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _push() -> intake_push.PushResult:
    return asyncio.run(
        intake_push.push_intake(None, Settings(), None, "uni-x", 1, 5)  # type: ignore[arg-type]
    )


def test_first_push_creates_the_intakes_own_source_and_scrapes_only_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch, _intake())
    result = _push()
    assert rig.names == ["save", "set_pushed", "enqueue"]
    assert result.pdf_id == "pdf-new000000001" and result.scrape == "enqueued"
    assert ("enqueue", "pdf-new000000001") in rig.calls  # ONLY this one source


def test_repush_replaces_content_under_the_same_pdf_id_and_never_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live chunks must keep serving until the manual cutover, so the old
    source is never flagged (flagging cascades to live chunks immediately)."""
    rig = _Rig(monkeypatch, _intake(pushed_pdf_source_id="pdf-existing0001"))
    result = _push()
    assert rig.names == ["replace", "set_pushed", "enqueue"]
    assert "flag" not in rig.names and "save" not in rig.names
    assert result.pdf_id == "pdf-existing0001"


def test_repush_after_the_source_was_removed_makes_a_new_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch, _intake(pushed_pdf_source_id="pdf-removed00001"))
    rig.replace_returns_none = True
    result = _push()
    assert rig.names == ["replace", "save", "set_pushed", "enqueue"]
    assert result.pdf_id == "pdf-new000000001"


def test_push_when_a_scrape_is_already_running_saves_but_reports_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch, _intake())
    rig.scrape_state = "busy"
    result = _push()
    assert result.scrape == "busy" and result.task_id is None
    assert "set_pushed" in rig.names  # content is saved either way


def test_inactive_intake_cannot_be_pushed(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(monkeypatch, _intake(status="inactive"))
    with pytest.raises(intake_push.IntakeInactiveError):
        _push()
    assert rig.calls == []


def test_intake_of_another_course_cannot_be_pushed(monkeypatch: pytest.MonkeyPatch) -> None:
    _Rig(monkeypatch, _intake(course_id=999))
    with pytest.raises(courses.IntakeNotFoundError):
        _push()


def _status(status: str) -> courses.Intake:
    return asyncio.run(
        intake_push.change_status(None, Settings(), None, "uni-x", 5, status, None, "tester")  # type: ignore[arg-type]
    )


def test_deactivating_flags_the_pdf_source_before_changing_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch, _intake(pushed_pdf_source_id="pdf-existing0001"))
    assert _status("inactive").status == "inactive"
    assert rig.names == ["flag", "set_status"]


def test_failed_flag_leaves_the_intake_active(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(monkeypatch, _intake(pushed_pdf_source_id="pdf-existing0001"))

    async def boom(*args: object) -> None:
        raise RuntimeError("pinecone down")

    monkeypatch.setattr("app.services.pdf_sources.flag_pdf_removed", boom)
    with pytest.raises(RuntimeError):
        _status("inactive")
    assert "set_status" not in rig.names


def test_deactivating_a_never_pushed_intake_flags_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(monkeypatch, _intake())
    _status("inactive")
    assert rig.names == ["set_status"]


def test_reactivating_never_flags_or_pushes(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(monkeypatch, _intake(status="inactive", pushed_pdf_source_id="pdf-existing0001"))
    _status("active")
    assert rig.names == ["set_status"]  # content returns only via push + cutover


# ── routes ────────────────────────────────────────────────────────────


def _patch_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    async def get_course(engine: object, uid: str, cid: int) -> Course:
        return _course()

    async def get_intake(engine: object, iid: int) -> Intake:
        return _intake()

    monkeypatch.setattr("app.services.courses.get_course", get_course)
    monkeypatch.setattr("app.services.courses.get_intake", get_intake)


def test_push_route(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_scope(monkeypatch)
    logged: list[str] = []

    async def fake_push(*args: object) -> intake_push.PushResult:
        return intake_push.PushResult(
            intake=_intake(), pdf_id="pdf-x", scrape="enqueued", task_id="t1"
        )

    async def fake_log(engine: object, user_id: str, action: str, **kw: object) -> None:
        logged.append(action)

    monkeypatch.setattr("app.services.intake_push.push_intake", fake_push)
    monkeypatch.setattr("app.services.activity.log_action", fake_log)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/courses/1/intakes/5/push")
    assert response.status_code == 200
    assert response.json()["scrape"] == "enqueued" and logged == ["course_intake_pushed"]


def test_push_route_inactive_is_409(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_scope(monkeypatch)

    async def fake_push(*args: object) -> intake_push.PushResult:
        raise intake_push.IntakeInactiveError(5)

    monkeypatch.setattr("app.services.intake_push.push_intake", fake_push)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.post("/universities/uni-x/courses/1/intakes/5/push").status_code == 409


def test_delete_routes_return_204_and_log(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_scope(monkeypatch)
    seen: list[str] = []

    async def del_intake(*args: object) -> None:
        seen.append("intake")

    async def del_course(*args: object) -> None:
        seen.append("course")

    async def fake_log(engine: object, user_id: str, action: str, **kw: object) -> None:
        seen.append(action)

    monkeypatch.setattr("app.services.intake_push.delete_intake", del_intake)
    monkeypatch.setattr("app.services.intake_push.delete_course", del_course)
    monkeypatch.setattr("app.services.activity.log_action", fake_log)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.delete("/universities/uni-x/courses/1/intakes/5").status_code == 204
        assert client.delete("/universities/uni-x/courses/1").status_code == 204
    assert seen == ["intake", "course_intake_deleted", "course", "course_deleted"]


def test_delete_course_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def missing(*args: object) -> None:
        raise courses.CourseNotFoundError(9)

    monkeypatch.setattr("app.services.intake_push.delete_course", missing)
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        assert client.delete("/universities/uni-x/courses/9").status_code == 404
