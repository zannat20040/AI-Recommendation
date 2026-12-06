"""The rewrite guard: wording may change, facts (numbers/dates) may not."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import courses as courses_service
from app.services import intake_rewrite
from app.services.courses import IntakeData
from app.services.intake_rewrite import RewrittenFields, apply_rewrite
from tests.conftest import ADMIN_AUTH_HEADERS


def test_rewrite_is_kept_when_numbers_are_unchanged() -> None:
    original = IntakeData(english_requirement="need ielts 6.0, 5.5 each skill")
    result = apply_rewrite(
        original,
        RewrittenFields(english_requirement="Applicants need IELTS 6.0 with 5.5 in each skill."),
    )
    assert result.data.english_requirement == "Applicants need IELTS 6.0 with 5.5 in each skill."
    assert result.rewritten == ["english_requirement"] and result.kept_original == []


def test_changed_added_or_dropped_numbers_keep_the_typed_text() -> None:
    original = IntakeData(fees="12000 per year", key_dates="apply by 8 Jan 2027")
    result = apply_rewrite(
        original,
        RewrittenFields(
            fees="The fee is GBP 13,000 a year.",  # changed number
            key_dates="Apply by January.",  # dropped numbers
        ),
    )
    assert result.data.fees == "12000 per year"
    assert result.data.key_dates == "apply by 8 Jan 2027"
    assert sorted(result.kept_original) == ["fees", "key_dates"]


def test_empty_fields_are_left_alone() -> None:
    result = apply_rewrite(IntakeData(), RewrittenFields(fees="invented 5000"))
    assert result.data.fees is None and result.rewritten == [] and result.kept_original == []


def test_nothing_typed_makes_no_ai_call() -> None:
    class Boom:
        model = "x"

        async def generate_structured(self, **kw: Any) -> Any:
            raise AssertionError("must not be called")

    result = asyncio.run(
        intake_rewrite.rewrite_intake(Boom(), IntakeData(), "October 2027")  # type: ignore[arg-type]
    )
    assert result.rewritten == []


def test_rewrite_route_returns_without_saving(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_intake(engine: object, intake_id: int) -> Any:
        return SimpleNamespace(course_id=3, label="October 2027")

    async def fake_get_course(engine: object, uid: str, course_id: int) -> Any:
        return object()

    async def fake_rewrite(llm: object, data: IntakeData, label: str) -> Any:
        assert label == "October 2027" and data.fees == "12000"
        return intake_rewrite.RewriteResult(
            data=data.model_copy(update={"fees": "GBP 12000 per year."}),
            rewritten=["fees"],
            kept_original=[],
        )

    monkeypatch.setattr(courses_service, "get_intake", fake_get_intake)
    monkeypatch.setattr(courses_service, "get_course", fake_get_course)
    monkeypatch.setattr(intake_rewrite, "rewrite_intake", fake_rewrite)
    monkeypatch.setattr("app.api.routes.courses.get_structured_llm", lambda s: object())
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/courses/3/intakes/9/rewrite", json={"fees": "12000"}
        )
    assert response.status_code == 200
    assert response.json()["data"]["fees"] == "GBP 12000 per year."


def test_add_course_from_text_goes_through_the_page_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import refresh_engine, universities

    async def exists(engine: object, uid: str) -> bool:
        return True

    seen: dict[str, Any] = {}

    async def fake_add(
        engine: Any, settings: Any, redis: Any, llm: Any, uid: str, text: str, **kw: Any
    ) -> Any:
        seen.update(uid=uid, text=text, **kw)
        return refresh_engine.TextImportResult(
            courses_created=1,
            intakes_created=3,
            intakes_updated=0,
            pdfs_pushed=3,
            scrape="enqueued",
        )

    monkeypatch.setattr(universities, "university_exists", exists)
    monkeypatch.setattr(refresh_engine, "add_from_text", fake_add)
    monkeypatch.setattr("app.api.routes.courses.get_structured_llm", lambda s: object())
    body = {
        "course_name": "BSc Accounting",
        "degree_level": "BSc",
        "text": "Intakes Feb, Jun, Oct 2027. " * 10,
    }
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        ok = client.post("/universities/uni-x/courses/from-text", json=body)
        short = client.post(
            "/universities/uni-x/courses/from-text", json={"course_name": "X", "text": "too short"}
        )
    assert ok.status_code == 200 and ok.json()["intakes_created"] == 3
    assert seen["uid"] == "uni-x" and seen["source_url"] is None
    assert seen["course_info"]["course_name"] == "BSc Accounting"
    assert short.status_code == 422
