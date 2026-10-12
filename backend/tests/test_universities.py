import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pycountry
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import scrape_progress, universities
from app.services.countries import InvalidCountryError, validate_country_name
from app.services.link_discovery import (
    DiscoveredLink,
    DiscoveryResult,
    LinkDiscoveryError,
    LinkDiscoveryNotConfiguredError,
    SiteUnreachableOrEmptyError,
)
from app.services.link_staleness import StaleWhitelistedLink
from app.services.universities import (
    UniversityAlreadyExistsError,
    UniversityCreate,
    UniversityNotFoundError,
    UniversityRead,
    UniversityRequirementsPatch,
)
from app.services.whitelist import (
    WhitelistEntry,
    WhitelistRemovedEntry,
    WhitelistResult,
    WhitelistUrlNotFoundError,
)
from tests.conftest import ADMIN_AUTH_HEADERS


def _read(payload: UniversityCreate, university_id: str) -> UniversityRead:
    return UniversityRead(
        **payload.model_dump()
        | {"master_university_id": university_id, "last_updated": datetime(2026, 7, 14)}
    )


def test_create_university_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(engine: object, payload: UniversityCreate) -> UniversityRead:
        return _read(payload, payload.master_university_id or "uni-generated")

    monkeypatch.setattr("app.services.universities.create_university", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities",
            json={
                "master_university_id": "uni-oxford",
                "university_name": "University of Oxford",
                "country": "United Kingdom",
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["master_university_id"] == "uni-oxford"
    assert body["university_name"] == "University of Oxford"
    assert body["min_ielts_required"] is None  # never confirmed by a scrape/PDF delta yet


def test_create_university_duplicate_returns_409(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(engine: object, payload: UniversityCreate) -> UniversityRead:
        raise UniversityAlreadyExistsError("uni-oxford")

    monkeypatch.setattr("app.services.universities.create_university", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities",
            json={
                "master_university_id": "uni-oxford",
                "university_name": "University of Oxford",
                "country": "United Kingdom",
            },
        )

    assert response.status_code == 409


def test_create_university_requires_name() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities", json={"master_university_id": "uni-x"})

    assert response.status_code == 422


def test_create_university_invalid_country_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_create(engine: object, payload: UniversityCreate) -> UniversityRead:
        raise InvalidCountryError("Narnia")

    monkeypatch.setattr("app.services.universities.create_university", fake_create)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities",
            json={"university_name": "University of Oxford", "country": "Narnia"},
        )

    assert response.status_code == 422
    assert "Narnia" in response.json()["detail"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_ielts_required": 0},
        {"min_ielts_required": 9},
        {"min_ielts_required": 6.5},
        {"min_pte_required": 10},
        {"min_pte_required": 90},
        {"min_ielts_equivalent_required": 0},
        {"min_ielts_equivalent_required": 9},
        {"min_cgpa_required": 0.01},
        {"min_cgpa_required": 100},
        {"max_study_gap_years": 0},
        {"max_study_gap_years": 20},
        {"moi_allowed": True},
        {"ielts_equivalent_allowed": False},
        {"scholarship_available": None},
    ],
)
def test_create_university_accepts_in_range_values(kwargs: dict) -> None:
    UniversityCreate(
        university_name="University of Oxford", country="United Kingdom", **kwargs
    )  # must not raise


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_ielts_required": 9.25},  # not a 0.5 increment
        {"min_ielts_required": 9.5},  # over 9
        {"min_ielts_required": -0.5},
        {"min_pte_required": 9},  # under 10
        {"min_pte_required": 91},  # over 90
        {"min_ielts_equivalent_required": 10},
        {"min_ielts_equivalent_required": -1},
        {"min_cgpa_required": 0},  # excluded lower bound
        {"min_cgpa_required": 100.5},
        {"max_study_gap_years": -1},
        {"max_study_gap_years": 21},
    ],
)
def test_create_university_rejects_out_of_range_values(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        UniversityCreate(university_name="University of Oxford", country="United Kingdom", **kwargs)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("United Kingdom", "United Kingdom"),
        ("united kingdom", "United Kingdom"),
        ("UK", "United Kingdom"),
        ("uk", "United Kingdom"),
        ("Russia", "Russian Federation"),
        ("USA", "United States"),
        ("Bangladesh", "Bangladesh"),
        # Real gaps found during Sprint 9's Excel import (2026-07-30): both
        # lookup() and search_fuzzy() failed on these common English names,
        # not just one tier -- confirmed against the installed pycountry.
        # Expected values for the 2 renamed-with-diacritics cases are derived
        # from pycountry itself (by ISO alpha-2), not hardcoded as literal
        # accented strings.
        ("Turkey", pycountry.countries.get(alpha_2="TR").name),  # official UN rename, 2022
        ("turkey", pycountry.countries.get(alpha_2="TR").name),
        ("Swaziland", "Eswatini"),  # official rename, 2018
        ("Cape Verde", "Cabo Verde"),  # official rename, 2013
        ("Ivory Coast", pycountry.countries.get(alpha_2="CI").name),
        ("Burma", "Myanmar"),
        # "St. X"/"St X" abbreviation -- real-checked against all 7 actual
        # Saint-prefixed pycountry names, not just Saint Kitts.
        ("St. Kitts and Nevis", "Saint Kitts and Nevis"),
        ("St Kitts and Nevis", "Saint Kitts and Nevis"),
        ("St. Lucia", "Saint Lucia"),
        ("St. Vincent and the Grenadines", "Saint Vincent and the Grenadines"),
        ("St. Helena", "Saint Helena, Ascension and Tristan da Cunha"),
        ("St. Pierre and Miquelon", "Saint Pierre and Miquelon"),
        ("St. Martin", "Saint Martin (French part)"),
        ("St. Barthelemy", pycountry.countries.get(alpha_2="BL").name),
        # already-correct "Saint X" form must still resolve (the expansion
        # regex only matches a leading "st"+separator, never "sa...")
        ("Saint Kitts and Nevis", "Saint Kitts and Nevis"),
    ],
)
def test_validate_country_name_resolves_to_canonical_form(value: str, expected: str) -> None:
    assert validate_country_name(value) == expected


@pytest.mark.parametrize("value", ["Narnia", "xyz", "not a country", "zzz", "12345"])
def test_validate_country_name_rejects_unrecognized_values(value: str) -> None:
    with pytest.raises(InvalidCountryError):
        validate_country_name(value)


def test_validate_country_name_st_expansion_requires_a_separator() -> None:
    """The "St."->"Saint " expansion only fires when "st" is followed by a
    period or whitespace -- a word that merely starts with those two letters
    (no real country does, but this guards the regex's word-boundary safety)
    must still fail normally, not get mangled into nonsense."""
    with pytest.raises(InvalidCountryError):
        validate_country_name("Stateland")


@pytest.mark.parametrize("value", ["a", "ab", "zz", "q", ""])
def test_validate_country_name_rejects_strings_under_three_characters(value: str) -> None:
    with pytest.raises(InvalidCountryError):
        validate_country_name(value)


def test_update_requirements_returns_updated_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(
        engine: object, redis: object, university_id: str, patch: UniversityRequirementsPatch
    ) -> UniversityRead:
        assert patch.model_dump(exclude_unset=True) == {"min_ielts_required": 6.5}
        return UniversityRead(
            master_university_id=university_id,
            university_name="University of Oxford",
            min_ielts_required=6.5,
            last_updated=datetime(2026, 7, 14),
        )

    monkeypatch.setattr("app.services.universities.update_requirements", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-oxford/requirements", json={"min_ielts_required": 6.5}
        )

    assert response.status_code == 200
    assert response.json()["min_ielts_required"] == 6.5


def test_update_requirements_unknown_university_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_update(
        engine: object, redis: object, university_id: str, patch: UniversityRequirementsPatch
    ) -> UniversityRead:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.universities.update_requirements", fake_update)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-does-not-exist/requirements", json={"min_ielts_required": 6.5}
        )

    assert response.status_code == 404


def test_rename_university_returns_updated_name(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rename(
        engine: object, redis: object, university_id: str, new_name: str
    ) -> UniversityRead:
        assert university_id == "uni-oxford"
        assert new_name == "Oxford University"
        return UniversityRead(
            master_university_id=university_id,
            university_name=new_name,
            last_updated=datetime(2026, 9, 26),
        )

    monkeypatch.setattr("app.services.universities.rename_university", fake_rename)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-oxford/name", json={"university_name": "Oxford University"}
        )

    assert response.status_code == 200
    assert response.json()["university_name"] == "Oxford University"


def test_rename_university_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rename(
        engine: object, redis: object, university_id: str, new_name: str
    ) -> UniversityRead:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.universities.rename_university", fake_rename)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch(
            "/universities/uni-does-not-exist/name", json={"university_name": "New Name"}
        )

    assert response.status_code == 404


def test_rename_university_rejects_blank_name() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.patch("/universities/uni-oxford/name", json={"university_name": ""})

    assert response.status_code == 422


class _UpdateReqResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def mappings(self) -> "_UpdateReqResult":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        return self._rows[0]


class _UpdateRequirementsEngine:
    """Fake engine for update_requirements(): current-row select, dynamic
    live UPDATE, field-supersede, one audit insert per touched field, final
    full-row select."""

    def __init__(self, current_row: dict[str, Any], full_row: dict[str, Any]) -> None:
        self.current_row = current_row
        self.full_row = full_row
        self.calls: list[tuple[str, Any]] = []

    def begin(self) -> Any:
        engine = self

        class _Ctx:
            async def __aenter__(self) -> Any:
                class _Conn:
                    async def execute(self, stmt: Any, params: dict[str, Any]) -> _UpdateReqResult:
                        if stmt is universities._SELECT_REQUIREMENTS_FOR_UPDATE:
                            return _UpdateReqResult([engine.current_row])
                        if stmt is universities._SUPERSEDE_PENDING_FIELDS:
                            engine.calls.append(("supersede", params))
                            return _UpdateReqResult()
                        if stmt is universities._INSERT_MANUAL_EDIT_AUDIT:
                            engine.calls.append(("insert_audit", params))
                            return _UpdateReqResult()
                        if stmt is universities._SELECT_FULL_METADATA_ROW:
                            return _UpdateReqResult([engine.full_row])
                        if "UPDATE university_metadata SET" in str(stmt):
                            engine.calls.append(("update_live", params))
                            return _UpdateReqResult()
                        raise AssertionError(f"unexpected statement: {stmt}")

                return _Conn()

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                pass

        return _Ctx()


_REQUIREMENTS_CURRENT_ROW = {
    "min_ielts_required": 6.0,
    "min_pte_required": None,
    "min_ielts_equivalent_required": None,
    "min_cgpa_required": None,
    "max_study_gap_years": None,
    "moi_allowed": None,
    "ielts_equivalent_allowed": None,
    "scholarship_available": None,
    "average_tuition_fee_annual_gbp": None,
    "average_living_cost_annual_gbp": None,
    "available_intakes": None,
    "available_degrees": None,
    "apply_url": None,
}

_REQUIREMENTS_FULL_ROW = _REQUIREMENTS_CURRENT_ROW | {
    "master_university_id": "uni-x",
    "university_name": "University of X",
    "country": None,
    "last_updated": datetime(2026, 7, 23),
}


def test_update_requirements_supersedes_a_pending_row_for_the_same_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Required scenario: a manual edit must clear any still-pending AI
    proposal for the SAME field -- a human already decided, so the stale
    proposal shouldn't linger and later confuse a review."""
    invalidated: list[str] = []

    async def fake_invalidate(redis: object, master_university_id: str) -> None:
        invalidated.append(master_university_id)

    monkeypatch.setattr(
        "app.services.universities.search_cache.invalidate_university", fake_invalidate
    )
    engine = _UpdateRequirementsEngine(
        dict(_REQUIREMENTS_CURRENT_ROW), dict(_REQUIREMENTS_FULL_ROW)
    )
    patch = UniversityRequirementsPatch(min_ielts_required=6.5)

    asyncio.run(universities.update_requirements(engine, None, "uni-x", patch))  # type: ignore[arg-type]

    assert invalidated == ["uni-x"]  # search cache invalidated on a real requirements update

    kinds = [entry[0] for entry in engine.calls]
    # supersede runs BEFORE the audit row is inserted
    assert kinds.index("supersede") < kinds.index("insert_audit")
    supersede_params = next(p for k, p in engine.calls if k == "supersede")
    assert supersede_params == {
        "master_university_id": "uni-x",
        "field_names": ["min_ielts_required"],
    }
    audit_params = next(p for k, p in engine.calls if k == "insert_audit")
    assert audit_params["field_name"] == "min_ielts_required"
    assert json.loads(audit_params["proposed_changes"]) == {"current": 6.0, "proposed": 6.5}


def test_update_requirements_accepts_apply_url_as_a_plain_non_array_assignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply_url is a plain string field, not one of the two TEXT[] columns
    -- must go through update_requirements' plain `field = :field` branch,
    not the CAST(...  AS TEXT[]) one _ARRAY_REQUIREMENT_FIELDS triggers."""
    monkeypatch.setattr(
        "app.services.universities.search_cache.invalidate_university",
        lambda redis, master_university_id: _async_noop(),
    )
    engine = _UpdateRequirementsEngine(
        dict(_REQUIREMENTS_CURRENT_ROW),
        dict(_REQUIREMENTS_FULL_ROW) | {"apply_url": "https://example.ac.uk/apply"},
    )
    patch = UniversityRequirementsPatch(apply_url="https://example.ac.uk/apply")

    result = asyncio.run(universities.update_requirements(engine, None, "uni-x", patch))  # type: ignore[arg-type]

    update_params = next(p for k, p in engine.calls if k == "update_live")
    assert update_params["apply_url"] == "https://example.ac.uk/apply"
    audit_params = next(p for k, p in engine.calls if k == "insert_audit")
    assert audit_params["field_name"] == "apply_url"
    assert result.apply_url == "https://example.ac.uk/apply"


async def _async_noop() -> None:
    pass


def test_update_requirements_patch_distinguishes_omitted_from_explicit_null() -> None:
    patch = UniversityRequirementsPatch(min_ielts_required=None, min_pte_required=65)
    fields = patch.model_dump(exclude_unset=True)
    assert fields == {"min_ielts_required": None, "min_pte_required": 65}
    assert "min_cgpa_required" not in fields  # omitted entirely -- untouched


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_ielts_required": 0},
        {"min_ielts_required": 9},
        {"min_ielts_required": 6.5},
        {"min_pte_required": 10},
        {"min_pte_required": 90},
        {"min_ielts_equivalent_required": 0},
        {"min_ielts_equivalent_required": 9},
        {"min_cgpa_required": 0.01},
        {"min_cgpa_required": 100},
        {"max_study_gap_years": 0},
        {"max_study_gap_years": 20},
        {"moi_allowed": True},
        {"ielts_equivalent_allowed": False},
        {"scholarship_available": None},
    ],
)
def test_update_requirements_patch_accepts_in_range_values(kwargs: dict) -> None:
    UniversityRequirementsPatch(**kwargs)  # must not raise


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_ielts_required": 9.25},  # not a 0.5 increment
        {"min_ielts_required": 9.5},  # over 9
        {"min_ielts_required": -0.5},
        {"min_pte_required": 9},  # under 10
        {"min_pte_required": 91},  # over 90
        {"min_ielts_equivalent_required": 10},
        {"min_ielts_equivalent_required": -1},
        {"min_cgpa_required": 0},  # excluded lower bound
        {"min_cgpa_required": 100.5},
        {"max_study_gap_years": -1},
        {"max_study_gap_years": 21},
    ],
)
def test_update_requirements_patch_rejects_out_of_range_values(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        UniversityRequirementsPatch(**kwargs)


def test_whitelist_returns_added_and_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(engine: object, university_id: str, urls: list[str]) -> WhitelistResult:
        return WhitelistResult(
            added=[WhitelistEntry(id=1, url=urls[0], normalized_url="x.com/fees")],
            skipped_existing=urls[1:],
        )

    monkeypatch.setattr("app.services.whitelist.add_urls", fake_add)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/whitelist",
            json={"urls": ["http://x.com/fees/", "https://x.com/fees?ref=nav"]},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["added"] == [{"id": 1, "url": "http://x.com/fees/", "normalized_url": "x.com/fees"}]
    assert body["skipped_existing"] == ["https://x.com/fees?ref=nav"]


def test_whitelist_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_add(engine: object, university_id: str, urls: list[str]) -> WhitelistResult:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.whitelist.add_urls", fake_add)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-missing/whitelist", json={"urls": ["https://x.com/fees"]}
        )

    assert response.status_code == 404


def test_whitelist_rejects_empty_url_list() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/whitelist", json={"urls": []})

    assert response.status_code == 422


def test_remove_whitelist_url_flags_not_deletes(monkeypatch: pytest.MonkeyPatch) -> None:
    flagged: dict[str, object] = {}

    async def fake_flag(
        engine: object, settings: object, redis: object, university_id: str, url_id: int
    ) -> WhitelistRemovedEntry:
        flagged["university_id"] = university_id
        flagged["url_id"] = url_id
        return WhitelistRemovedEntry(id=url_id, url="https://x.com/dead", status="removed")

    monkeypatch.setattr("app.services.whitelist.flag_url_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/whitelist/15/remove")

    assert response.status_code == 200
    assert response.json() == {
        "id": 15,
        "url": "https://x.com/dead",
        "status": "removed",
        "chunks_superseded": 0,
        "chunks_flagged": 0,
    }
    assert flagged == {"university_id": "uni-x", "url_id": 15}


def test_remove_whitelist_url_unknown_id_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_flag(
        engine: object, settings: object, redis: object, university_id: str, url_id: int
    ) -> WhitelistRemovedEntry:
        raise WhitelistUrlNotFoundError(url_id)

    monkeypatch.setattr("app.services.whitelist.flag_url_removed", fake_flag)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/whitelist/999/remove")

    assert response.status_code == 404


def _patch_scrape_lock(
    monkeypatch: pytest.MonkeyPatch,
    *,
    acquired: bool,
    in_flight: str | None = None,
    holder_alive: bool = True,
) -> dict[str, object]:
    """Redis-faithful lock fake (same pattern as test_cutover.py's
    _patch_cutover_locks): acquire fails while held, release frees for the
    owner -- needed for enqueue_scrape's own stale-takeover path (2026-08-05),
    not just a fixed True/False acquire result."""
    held = in_flight if not acquired else None
    lock_calls: dict[str, object] = {"released": None, "acquired": []}

    async def fake_acquire(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> bool:
        nonlocal held
        lock_calls["acquired_with"] = (university_id, task_id)
        lock_calls["acquired"].append((university_id, task_id, kind))  # type: ignore[union-attr]
        if held is None:
            held = task_id
            return True
        return False

    async def fake_holder(redis: object, university_id: str, kind: str = "scrape") -> str | None:
        return held

    async def fake_elapsed_seconds(
        redis: object, university_id: str, kind: str = "scrape"
    ) -> int | None:
        return 137 if held else None  # arbitrary real-looking non-zero value

    async def fake_release(
        redis: object, university_id: str, task_id: str, kind: str = "scrape"
    ) -> None:
        nonlocal held
        lock_calls["released"] = (university_id, task_id)
        if held == task_id:
            held = None

    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)
    monkeypatch.setattr("app.services.scrape_lock.holder", fake_holder)
    monkeypatch.setattr("app.services.scrape_lock.elapsed_seconds", fake_elapsed_seconds)
    monkeypatch.setattr("app.services.scrape_lock.release", fake_release)
    # never let route tests hit the real Celery inspect (it needs a live broker) --
    # same reasoning as test_cutover.py's _patch_cutover_locks
    monkeypatch.setattr("app.api.routes.universities.task_is_alive", lambda task_id: holder_alive)
    return lock_calls


def test_scrape_runs_returns_recent_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_list_runs(
        engine: object, university_id: str, limit: int
    ) -> list[scrape_progress.ScrapeRun]:
        return [
            scrape_progress.ScrapeRun(
                id=1,
                task_id="task-1",
                master_university_id=university_id,
                scrape_type="full",
                status="running",
                started_at=datetime(2026, 10, 6, 10, 0, 0),
                finished_at=None,
                current_stages=[
                    scrape_progress.CurrentStage(
                        stage="chunk_and_tag",
                        label="Chunking + program tagging",
                        started_at=datetime(2026, 10, 6, 10, 2, 0),
                    ),
                    scrape_progress.CurrentStage(
                        stage="delta_check",
                        label="Fact-check delta extraction",
                        started_at=datetime(2026, 10, 6, 10, 2, 0),
                    ),
                ],
                stages=[
                    scrape_progress.StageEvent(
                        stage="fetch_pages",
                        label="Fetching whitelist pages",
                        started_at=datetime(2026, 10, 6, 10, 0, 0),
                        finished_at=datetime(2026, 10, 6, 10, 2, 0),
                        duration_seconds=120.0,
                        detail={"pages_scraped": 5, "pages_failed": 0},
                    )
                ],
                error=None,
                result=None,
            )
        ]

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scrape_progress.list_runs_for_university", fake_list_runs)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-x/scrape-runs")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["status"] == "running"
    assert {s["stage"] for s in body[0]["current_stages"]} == {"chunk_and_tag", "delta_check"}
    assert body[0]["stages"][0]["duration_seconds"] == 120.0


def test_scrape_runs_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return False

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities/uni-missing/scrape-runs")

    assert response.status_code == 404


def test_scrape_enqueues_task_and_returns_202(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    enqueued: dict[str, object] = {}

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        enqueued["args"] = args
        enqueued["task_id"] = task_id
        enqueued["kwargs"] = kwargs
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    lock_calls = _patch_scrape_lock(monkeypatch, acquired=True)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 202
    body = response.json()
    assert body["master_university_id"] == "uni-x"
    assert body["task_id"] == enqueued["task_id"]  # the lock's task id is the enqueued one
    assert body["stale_lock_takeover"] is False
    assert enqueued["args"] == ["uni-x"]
    # no body -> full scrape, no source filter
    assert enqueued["kwargs"] == {"url_ids": None, "pdf_ids": None}
    assert lock_calls["acquired_with"] == ("uni-x", body["task_id"])
    assert lock_calls["released"] is None  # the worker releases, not the endpoint


def test_scrape_logs_activity_as_full_scrape(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        return SimpleNamespace(id=task_id)

    logged: dict[str, object] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)
    _patch_scrape_lock(monkeypatch, acquired=True)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 202
    assert logged["action"] == "scrape_started"
    assert logged["entity_id"] == "uni-x"
    assert logged["detail"] == "full scrape"


def test_selective_scrape_logs_activity_with_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_find_missing(
        engine: object, university_id: str, url_ids: object, pdf_ids: object
    ) -> tuple[list[int], list[str]]:
        return [], []

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        return SimpleNamespace(id=task_id)

    logged: dict[str, object] = {}

    async def fake_log_action(engine: object, user_id: str, action: str, **kwargs: object) -> None:
        logged["action"] = action
        logged.update(kwargs)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scraping.find_missing_source_ids", fake_find_missing)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    monkeypatch.setattr("app.services.activity.log_action", fake_log_action)
    _patch_scrape_lock(monkeypatch, acquired=True)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/scrape", json={"url_ids": [1, 2], "pdf_ids": None}
        )

    assert response.status_code == 202
    assert logged["detail"] == "selective: 2 url(s), 0 pdf(s)"


def test_scrape_takes_over_a_stale_lock_of_a_dead_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real fix (2026-08-05): before this, enqueue_scrape used a plain
    acquire() with no stale-takeover -- a scrape lock orphaned by a killed
    worker had no way to clear before its full 30-minute TTL. Mirrors
    test_cutover.py's test_enqueue_cutover_takes_over_stale_locks_of_a_dead_task."""

    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    enqueued: dict[str, object] = {}

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        enqueued["task_id"] = task_id
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    lock_calls = _patch_scrape_lock(
        monkeypatch, acquired=False, in_flight="task-dead", holder_alive=False
    )

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 202
    body = response.json()
    assert body["stale_lock_takeover"] is True
    assert body["task_id"] == enqueued["task_id"]
    # the dead task's lock was released via compare-and-delete, then re-acquired
    assert lock_calls["released"] == ("uni-x", "task-dead")


def test_selective_scrape_passes_source_ids_to_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_missing(
        engine: object,
        university_id: str,
        url_ids: list[int] | None,
        pdf_ids: list[str] | None,
    ) -> tuple[list[int], list[str]]:
        return [], []  # all requested ids are valid, active sources

    enqueued: dict[str, object] = {}

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        enqueued["kwargs"] = kwargs
        return SimpleNamespace(id=task_id)

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scraping.find_missing_source_ids", fake_missing)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    _patch_scrape_lock(monkeypatch, acquired=True)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/scrape", json={"url_ids": [15, 16], "pdf_ids": ["pdf-abc"]}
        )

    assert response.status_code == 202
    assert enqueued["kwargs"] == {"url_ids": [15, 16], "pdf_ids": ["pdf-abc"]}


def test_selective_scrape_rejects_unknown_source_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    async def fake_missing(
        engine: object,
        university_id: str,
        url_ids: list[int] | None,
        pdf_ids: list[str] | None,
    ) -> tuple[list[int], list[str]]:
        return [99], []

    async def fake_acquire(*args: object, **kwargs: object) -> bool:
        raise AssertionError("invalid selection must never reach the lock")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr("app.services.scraping.find_missing_source_ids", fake_missing)
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape", json={"url_ids": [15, 99]})

    assert response.status_code == 422
    assert "[99]" in response.json()["detail"]


def test_selective_scrape_rejects_an_empty_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape", json={})

    assert response.status_code == 422
    assert "omit the body to scrape everything" in response.json()["detail"]


def test_scrape_while_in_flight_returns_409_without_enqueuing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    def fake_apply_async(args: list[str], task_id: str) -> SimpleNamespace:
        raise AssertionError("must not enqueue while a scrape is in flight")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    _patch_scrape_lock(monkeypatch, acquired=False, in_flight="task-already-running")

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "already running" in detail["message"]
    assert detail["task_id"] == "task-already-running"
    assert detail["elapsed_seconds"] == 137


def test_scrape_releases_lock_when_enqueue_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return True

    def fake_apply_async(
        args: list[str], task_id: str, kwargs: dict[str, object] | None = None
    ) -> SimpleNamespace:
        raise RuntimeError("broker down")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    lock_calls = _patch_scrape_lock(monkeypatch, acquired=True)

    with TestClient(app, raise_server_exceptions=False, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/scrape")

    assert response.status_code == 500
    university_id, task_id = lock_calls["released"]  # type: ignore[misc]
    assert university_id == "uni-x"
    assert task_id == lock_calls["acquired_with"][1]  # type: ignore[index]


def test_scrape_unknown_university_returns_404_without_enqueuing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exists(engine: object, university_id: str) -> bool:
        return False

    def fake_apply_async(args: list[str], task_id: str) -> SimpleNamespace:
        raise AssertionError("must not enqueue for an unknown university")

    async def fake_acquire(redis: object, university_id: str, task_id: str) -> bool:
        raise AssertionError("must not touch the lock for an unknown university")

    monkeypatch.setattr("app.services.universities.university_exists", fake_exists)
    monkeypatch.setattr(
        "app.api.routes.universities.scrape_university.apply_async", fake_apply_async
    )
    monkeypatch.setattr("app.services.scrape_lock.acquire", fake_acquire)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-missing/scrape")

    assert response.status_code == 404


def test_review_delta_route_returns_resolved_field(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.metadata_delta import ResolvedField

    captured: dict[str, object] = {}

    async def fake_resolve(
        engine: object, university_id: str, field_id: int, action: str, edited_value: object
    ) -> ResolvedField:
        captured["args"] = (university_id, field_id, action, edited_value)
        return ResolvedField(
            field_row_id=field_id,
            field_name="average_tuition_fee_annual_gbp",
            action="edit",
            applied_value=16000,
        )

    monkeypatch.setattr("app.services.metadata_delta.resolve_pending_field", fake_resolve)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/delta/45/review",
            json={"action": "edit", "value": "16000"},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["field_row_id"] == 45
    assert body["applied_value"] == 16000
    assert captured["args"] == ("uni-x", 45, "edit", "16000")


def test_review_delta_route_maps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.metadata_delta import (
        DeltaNotFoundError,
        DeltaNotReviewableError,
        DeltaReviewValidationError,
    )

    cases = [
        (DeltaNotFoundError(45), 404),
        (DeltaNotReviewableError("field-row 45 already went live"), 409),
        (DeltaReviewValidationError("edit requires a value"), 422),
    ]
    for exc, expected_status in cases:

        async def fake_resolve(*args: object, _exc: Exception = exc) -> object:
            raise _exc

        monkeypatch.setattr("app.services.metadata_delta.resolve_pending_field", fake_resolve)
        with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
            response = client.post("/universities/uni-x/delta/45/review", json={"action": "keep"})
        assert response.status_code == expected_status, str(exc)


def test_discover_links_returns_tagged_candidates_and_stale_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> DiscoveryResult:
        return DiscoveryResult(
            links=[
                DiscoveredLink(
                    url="https://x.ac.uk/tuition-fees",
                    normalized_url="x.ac.uk/tuition-fees",
                    suggested_data_type="tuition_fees",
                    already_whitelisted=False,
                ),
                DiscoveredLink(
                    url="https://x.ac.uk/accommodation",
                    normalized_url="x.ac.uk/accommodation",
                    suggested_data_type="accommodation",
                    already_whitelisted=True,
                ),
            ],
            stale_whitelisted=[
                StaleWhitelistedLink(
                    id=7,
                    url="https://x.ac.uk/old-fees-page",
                    normalized_url="x.ac.uk/old-fees-page",
                    reason="HTTP 404",
                )
            ],
        )

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 200
    body = response.json()
    assert len(body["links"]) == 2
    assert body["links"][0]["suggested_data_type"] == "tuition_fees"
    assert body["links"][1]["already_whitelisted"] is True
    # the other direction of the sync diff: probe-confirmed gone, with evidence
    assert body["stale_whitelisted"] == [
        {
            "id": 7,
            "url": "https://x.ac.uk/old-fees-page",
            "normalized_url": "x.ac.uk/old-fees-page",
            "reason": "HTTP 404",
        }
    ]


def test_discover_links_rejects_more_than_five_keywords() -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/discover-links",
            json={
                "url": "https://x.ac.uk",
                "search": "fees, apply, housing, visa, intake, ranking",
            },
        )

    assert response.status_code == 422
    assert "at most 5 comma-separated keywords, got 6" in response.text


def test_discover_links_unconfigured_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise LinkDiscoveryNotConfiguredError()

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 503
    assert "FIRECRAWL_API_KEY" in response.json()["detail"]


def test_discover_links_seed_only_site_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise SiteUnreachableOrEmptyError("https://not-a-real-site-xyz123.com")

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/discover-links",
            json={"url": "https://not-a-real-site-xyz123.com"},
        )

    assert response.status_code == 422
    assert "unreachable, empty, or the URL is misspelled" in response.json()["detail"]


def test_discover_links_upstream_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_discover(*args: object, **kwargs: object) -> list[DiscoveredLink]:
        raise LinkDiscoveryError("Firecrawl map request failed: boom")

    monkeypatch.setattr("app.services.link_discovery.discover_links", fake_discover)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post(
            "/universities/uni-x/discover-links", json={"url": "https://x.ac.uk"}
        )

    assert response.status_code == 502


def test_remove_excel_data_flags_and_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.excel_removal import RemoveExcelDataReport

    called: dict[str, object] = {}

    async def fake_remove(
        engine: object, settings: object, redis: object, university_id: str
    ) -> RemoveExcelDataReport:
        called["university_id"] = university_id
        return RemoveExcelDataReport(
            master_university_id=university_id, chunks_flagged=3, data_source="scraped"
        )

    monkeypatch.setattr("app.services.excel_removal.remove_excel_data", fake_remove)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/remove-excel-data")

    assert response.status_code == 200
    assert response.json() == {
        "master_university_id": "uni-x",
        "chunks_flagged": 3,
        "data_source": "scraped",
    }
    assert called == {"university_id": "uni-x"}


def test_remove_excel_data_unknown_university_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_remove(
        engine: object, settings: object, redis: object, university_id: str
    ) -> object:
        raise UniversityNotFoundError(university_id)

    monkeypatch.setattr("app.services.excel_removal.remove_excel_data", fake_remove)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-does-not-exist/remove-excel-data")

    assert response.status_code == 404


def test_remove_excel_data_pinecone_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.excel_removal import RemoveExcelCascadeError

    async def fake_remove(
        engine: object, settings: object, redis: object, university_id: str
    ) -> object:
        raise RemoveExcelCascadeError("flagging excel chunks in Pinecone failed (boom)")

    monkeypatch.setattr("app.services.excel_removal.remove_excel_data", fake_remove)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.post("/universities/uni-x/remove-excel-data")

    assert response.status_code == 502


# ── auth gating: every route on this router shares universities.py's own
# require_shared_secret dependency, added in the pre-deploy security fix
# (was previously wide open -- see docs/roadmap.md). Mirrors
# test_student_submissions.py's own gate tests for the same dependency. ──


@pytest.mark.enforce_admin_auth
def test_delete_university_returns_401_without_login() -> None:
    # 2026-08-03: these routes moved off the shared secret entirely, onto
    # the real per-user RBAC system (app.core.admin_auth) -- no session
    # header at all now means "not logged in", not "wrong secret".
    with TestClient(app) as client:
        response = client.delete("/universities/uni-x")
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_purge_returns_401_with_invalid_session() -> None:
    with TestClient(app, headers={"X-Admin-Session": "not-a-real-token"}) as client:
        response = client.post("/universities/uni-x/purge")
    assert response.status_code == 401


def test_list_universities_succeeds_with_correct_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list(engine: object) -> list:
        return []

    monkeypatch.setattr("app.services.overview.list_universities", fake_list)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get("/universities")

    assert response.status_code == 200  # not 401 -- proves the secret gate passed
    assert response.json() == []
