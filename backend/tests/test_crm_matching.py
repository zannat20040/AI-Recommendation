"""POST /crm/matches -- the CRM's own live-invoke matching route
(app/api/routes/student_submissions.py's crm_router), returning the
FULL-depth result directly: no lock, no email gate, no PDF report.
Same shared-secret gate (app.core.auth.require_shared_secret) as every
other /crm/* route -- see test_student_submissions.py's own "auth
gating" section for the gate's own dedicated tests; this file focuses on
this route's own real behavior (full depth, conditional persistence)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.matching import MatchResult, RankedCandidate
from app.services.widget import StudentProfilePayload

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
    "priority": "low",
}


def _full_result() -> MatchResult:
    return MatchResult(
        path="university_fallback",
        opening_message="deep opening",
        opening_message_shallow="shallow opening",
        closing_advice="deep closing",
        closing_advice_shallow="shallow closing",
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Uni A",
                rank=1,
                justification="deep justification",
                justification_shallow="shallow justification",
            )
        ],
    )


def test_crm_matches_returns_401_without_the_shared_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.post("/crm/matches", json=_CORE_FIELDS)
    assert response.status_code == 401


def test_crm_matches_returns_full_depth_with_the_correct_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        captured["student"] = payload
        return _full_result()

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr("app.api.routes.student_submissions.search", fake_search)
        response = client.post(
            "/crm/matches", json=_CORE_FIELDS, headers={"X-Shared-Secret": "top-secret"}
        )

    assert response.status_code == 200
    body = response.json()
    assert "student" in captured  # search() was actually invoked
    # full depth: the deep text, never the shallow sibling
    assert body["opening_message"] == "deep opening"
    assert body["closing_advice"] == "deep closing"
    assert body["ranked_candidates"][0]["justification"] == "deep justification"
    assert body["opening_message_shallow"] is None
    assert body["closing_advice_shallow"] is None


def test_crm_matches_persists_when_a_submission_id_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return _full_result()

    async def fake_persist_ai_response(
        engine: object, submission_id: str, response_json: str
    ) -> None:
        captured["submission_id"] = submission_id

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr("app.api.routes.student_submissions.search", fake_search)
        monkeypatch.setattr(
            "app.api.routes.student_submissions.persist_ai_response", fake_persist_ai_response
        )
        response = client.post(
            "/crm/matches",
            json={**_CORE_FIELDS, "submission_id": "sub-crmtest001"},
            headers={"X-Shared-Secret": "top-secret"},
        )

    assert response.status_code == 200
    assert captured["submission_id"] == "sub-crmtest001"


def test_crm_matches_skips_persistence_without_a_submission_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_search(
        engine: object, settings: object, redis: object, payload: StudentProfilePayload
    ) -> MatchResult:
        return _full_result()

    def never_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("persist_ai_response must not be called without a submission_id")

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr("app.api.routes.student_submissions.search", fake_search)
        monkeypatch.setattr("app.api.routes.student_submissions.persist_ai_response", never_called)
        response = client.post(
            "/crm/matches", json=_CORE_FIELDS, headers={"X-Shared-Secret": "top-secret"}
        )

    assert response.status_code == 200
