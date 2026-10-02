"""Tests for app/services/crm_client.py -- the real, read-only CRM
course-detail API client (app.shabujglobal.com). Every call here is
against a fake httpx client (canned responses); the one real, live call
this integration ever needed was made manually during planning (see
session history) and deliberately never automated into a test -- these
tests protect the LOGIC (pagination, field mapping, token caching),
not the live network call itself.
"""

import asyncio

import httpx
import pytest

from app.core.config import Settings
from app.services import crm_client


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    async def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value.encode()


class _FakeClient:
    """Stands in for httpx.AsyncClient -- serves canned login/course-detail
    responses, records every call for assertions."""

    def __init__(
        self,
        login_response: dict,
        pages: list[dict],
        upload_responses: list[httpx.Response] | None = None,
    ) -> None:
        self.login_response = login_response
        self.pages = list(pages)
        self.upload_responses = list(upload_responses) if upload_responses else None
        self.get_calls: list[dict] = []
        self.post_calls: list[dict] = []
        self.upload_calls: list[dict] = []
        self._next_get_status = 200

    async def post(
        self,
        url: str,
        timeout: int,
        json: dict | None = None,
        headers: dict | None = None,
        files: dict | None = None,
    ) -> httpx.Response:
        if files is not None:
            self.upload_calls.append({"url": url, "headers": headers, "files": files})
            if self.upload_responses:
                return self.upload_responses.pop(0)
            return httpx.Response(
                200,
                json={"status": True, "data": {"url": "https://cdn.example/f.pdf"}},
                request=httpx.Request("POST", url),
            )
        self.post_calls.append(json)
        return httpx.Response(200, json=self.login_response, request=httpx.Request("POST", url))

    async def get(
        self, url: str, headers: dict, timeout: int, params: dict | None = None
    ) -> httpx.Response:
        self.get_calls.append({"url": url, "params": params, "headers": headers})
        status = self._next_get_status
        self._next_get_status = 200
        if status == 401:
            # A 401 never consumes a real page -- fetch_crm_courses retries
            # the SAME page after re-login, so the queued page must still
            # be there for that retry.
            return httpx.Response(401, json={}, request=httpx.Request("GET", url))
        page = self.pages.pop(0) if self.pages else {"status": True, "data": [], "total": 0}
        return httpx.Response(status, json=page, request=httpx.Request("GET", url))


def _settings() -> Settings:
    return Settings(
        crm_api_base_url="https://fake-crm.example/api",
        crm_api_email="test@example.com",
        crm_api_password="secret",
    )


# ---------------------------------------------------------------------------
# parse_formatted_tuition
# ---------------------------------------------------------------------------


def test_parse_formatted_tuition_extracts_currency_and_amount() -> None:
    amount, currency = crm_client.parse_formatted_tuition("GBP 32,800.00", None, None)
    assert amount == "32800.00"
    assert currency == "GBP"


def test_parse_formatted_tuition_falls_back_when_missing() -> None:
    amount, currency = crm_client.parse_formatted_tuition(None, 15000, "USD")
    assert amount == "15000"
    assert currency == "USD"


def test_parse_formatted_tuition_falls_back_to_gbp_when_currency_missing_too() -> None:
    amount, currency = crm_client.parse_formatted_tuition(None, None, None)
    assert amount == ""
    assert currency == "GBP"


def test_parse_formatted_tuition_prefers_formatted_over_unreliable_raw_fields() -> None:
    """Real-confirmed case (Strathclyde, 2026-09-26 planning): raw
    tuition_fee was 0 for every row while formatted_tuition_fee had the
    real amount -- the formatted field must always win when present."""
    amount, currency = crm_client.parse_formatted_tuition("EUR 9,500", 0, None)
    assert amount == "9500"
    assert currency == "EUR"


# ---------------------------------------------------------------------------
# crm_record_to_row
# ---------------------------------------------------------------------------


def _record(**overrides: object) -> dict:
    record = {
        "id": 501,
        "course_duration": "1 year",
        "academic_requirement": "2:2 or above",
        "english_requirement": "IELTS 6.5 overall, no band below 6.0",
        "tuition_fee": 0,
        "tuition_fee_plain": 0,
        "currency": None,
        "formatted_tuition_fee": "GBP 24,500.00",
        "course": {"id": 9, "type": "Post Graduate", "name": "MBA"},
        "country": {"id": 1, "name": "United Kingdom"},
        "intake": {"id": 3, "name": "September 2026"},
        "university": {"id": 77, "name": "University of Strathclyde", "address": "TBA"},
    }
    record.update(overrides)
    return record


def test_crm_record_to_row_maps_core_fields() -> None:
    row = crm_client.crm_record_to_row(_record())
    assert row["University"] == "University of Strathclyde"
    assert row["Course Name"] == "MBA"
    assert row["Degree Level"] == "Post Graduate"
    assert row["Country"] == "United Kingdom"
    assert row["Intakes"] == "September 2026"
    assert row["Duration"] == "1 year"
    assert row["Academic Requirement"] == "2:2 or above"
    assert row["English Notes"] == "IELTS 6.5 overall, no band below 6.0"
    assert row["Annual Tuition"] == "24500.00"
    assert row["Currency"] == "GBP"
    assert row["_crm_course_id"] == "501"
    assert row["_crm_university_id"] == "77"


def test_crm_record_to_row_leaves_campus_blank() -> None:
    """CRM has no reliable campus concept -- university.address (here
    "TBA") must never be used, real-confirmed too unreliable."""
    row = crm_client.crm_record_to_row(_record())
    assert row["Campus"] == ""


def test_crm_record_to_row_leaves_never_populated_columns_blank() -> None:
    row = crm_client.crm_record_to_row(_record())
    for column in (
        "Study Mode",
        "Programme Period",
        "English Test Type",
        "English Min Score",
        "Country-Specific Requirements",
        "Required Documents",
        "Additional Requirements",
        "Scholarship Name",
    ):
        assert row[column] == ""


def test_crm_record_to_row_handles_missing_nested_objects() -> None:
    """Real API responses can have null nested objects -- must not crash."""
    record = _record(course=None, country=None, intake=None, university=None)
    row = crm_client.crm_record_to_row(record)
    assert row["University"] == ""
    assert row["Course Name"] == ""
    assert row["_crm_university_id"] == ""


# ---------------------------------------------------------------------------
# get_token / login
# ---------------------------------------------------------------------------


def test_get_token_logs_in_and_caches_in_redis() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok-abc"}}, pages=[]
    )
    redis = FakeRedis()

    async def _run() -> str:
        return await crm_client.get_token(client, redis, _settings())

    token = asyncio.run(_run())
    assert token == "tok-abc"
    assert len(client.post_calls) == 1
    assert client.post_calls[0] == {"email": "test@example.com", "password": "secret"}
    assert redis.store["crm_api:access_token"] == b"tok-abc"


def test_get_token_reuses_cached_token_without_relogin() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "should-not-be-used"}}, pages=[]
    )
    redis = FakeRedis()
    redis.store["crm_api:access_token"] = b"cached-tok"

    async def _run() -> str:
        return await crm_client.get_token(client, redis, _settings())

    token = asyncio.run(_run())
    assert token == "cached-tok"
    assert len(client.post_calls) == 0  # no real login call made


def test_get_token_force_refresh_always_relogs_in() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "fresh-tok"}}, pages=[]
    )
    redis = FakeRedis()
    redis.store["crm_api:access_token"] = b"stale-tok"

    async def _run() -> str:
        return await crm_client.get_token(client, redis, _settings(), force_refresh=True)

    token = asyncio.run(_run())
    assert token == "fresh-tok"
    assert redis.store["crm_api:access_token"] == b"fresh-tok"


def test_get_token_raises_crm_auth_error_on_failed_login() -> None:
    client = _FakeClient(
        login_response={"status": False, "message": "invalid credentials"}, pages=[]
    )
    redis = FakeRedis()

    async def _run() -> None:
        with pytest.raises(crm_client.CrmAuthError, match="invalid credentials"):
            await crm_client.get_token(client, redis, _settings())

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# fetch_crm_courses
# ---------------------------------------------------------------------------


def test_fetch_crm_courses_paginates_using_real_total_field() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[
            {"status": True, "data": [_record(id=1)], "total": 2},
            {"status": True, "data": [_record(id=2)], "total": 2},
        ],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings(), page_size=1)

    rows = asyncio.run(_run())
    assert [r["_crm_course_id"] for r in rows] == ["1", "2"]
    assert len(client.get_calls) == 2


def test_fetch_crm_courses_always_sends_fetch_all_and_student_type() -> None:
    """fetchAll=true is REQUIRED -- without it the CRM silently scopes
    results to "records created by this login user" (per the CRM's own
    docs), a real data-completeness bug if ever dropped."""
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[{"status": True, "data": [], "total": 0}],
    )
    redis = FakeRedis()

    async def _run() -> None:
        await crm_client.fetch_crm_courses(client, redis, _settings())

    asyncio.run(_run())
    params = client.get_calls[0]["params"]
    assert params["fetchAll"] == "true"
    assert params["studentType"] == "international"
    assert client.get_calls[0]["headers"] == {"Authorization": "Bearer tok"}


def test_fetch_crm_courses_stops_on_empty_page_even_if_total_says_more() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[{"status": True, "data": [], "total": 999}],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings())

    rows = asyncio.run(_run())
    assert rows == []
    assert len(client.get_calls) == 1


def test_fetch_crm_courses_relogs_in_once_on_401_then_retries() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok-1"}},
        pages=[{"status": True, "data": [_record(id=1)], "total": 1}],
    )
    redis = FakeRedis()
    redis.store["crm_api:access_token"] = b"expired-tok"
    client._next_get_status = 401

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings())

    rows = asyncio.run(_run())
    assert len(rows) == 1
    # one failed 401 call + one successful retry after re-login
    assert len(client.get_calls) == 2
    assert len(client.post_calls) == 1  # the one re-login
    assert client.get_calls[1]["headers"] == {"Authorization": "Bearer tok-1"}


def test_fetch_crm_courses_with_no_intake_ids_sends_no_intake_param() -> None:
    """Backward-compat: intake_ids=None (the default) must behave exactly
    like before this param existed -- no intakeId key at all, not even a
    blank one."""
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[{"status": True, "data": [_record(id=1)], "total": 1}],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings())

    asyncio.run(_run())
    assert "intakeId" not in client.get_calls[0]["params"]


def test_fetch_crm_courses_with_one_intake_id_sends_the_real_intake_param() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[{"status": True, "data": [_record(id=1)], "total": 1}],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings(), intake_ids=[55])

    asyncio.run(_run())
    assert client.get_calls[0]["params"]["intakeId"] == 55


def test_fetch_crm_courses_with_multiple_intake_ids_fetches_each_and_merges() -> None:
    """Real CRM behavior (2026-10, confirmed live): intakeId only supports
    ONE value per request -- an array-style multi-value request 500s on
    the CRM's own side. Multiple selected intakes are fetched one real,
    separately-paginated request chain at a time and merged here."""
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[
            {"status": True, "data": [_record(id=1)], "total": 1},  # intake 55's one page
            {"status": True, "data": [_record(id=2)], "total": 1},  # intake 49's one page
        ],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings(), intake_ids=[55, 49])

    rows = asyncio.run(_run())
    assert sorted(r["_crm_course_id"] for r in rows) == ["1", "2"]
    assert client.get_calls[0]["params"]["intakeId"] == 55
    assert client.get_calls[1]["params"]["intakeId"] == 49


def test_fetch_crm_courses_with_multiple_intake_ids_deduplicates_by_course_id() -> None:
    """Belt-and-suspenders: if the same course row somehow came back under
    two different intake ids (shouldn't happen given the CRM's own real
    filter, but matched by _crm_course_id either way), it must appear
    once in the merged result, not twice."""
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[
            {"status": True, "data": [_record(id=1)], "total": 1},
            {"status": True, "data": [_record(id=1)], "total": 1},
        ],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_courses(client, redis, _settings(), intake_ids=[55, 49])

    rows = asyncio.run(_run())
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# fetch_crm_intakes
# ---------------------------------------------------------------------------


def test_fetch_crm_intakes_hits_the_real_intake_endpoint() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[
            {
                "status": True,
                "message": "Intakes retrieved successfully",
                "data": [
                    {"id": 65, "name": "September 2027", "status": True, "deadline": None},
                    {"id": 44, "name": "2025", "status": False, "deadline": None},
                ],
                "total": 2,
            }
        ],
    )
    redis = FakeRedis()

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_intakes(client, redis, _settings())

    intakes = asyncio.run(_run())
    assert intakes == [
        {"id": 65, "name": "September 2027", "status": True, "deadline": None},
        {"id": 44, "name": "2025", "status": False, "deadline": None},
    ]
    assert client.get_calls[0]["url"] == "https://fake-crm.example/api/intake"


def test_fetch_crm_intakes_relogs_in_once_on_401() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok-1"}},
        pages=[{"status": True, "data": [{"id": 1, "name": "x", "status": True}], "total": 1}],
    )
    redis = FakeRedis()
    redis.store["crm_api:access_token"] = b"expired-tok"
    client._next_get_status = 401

    async def _run() -> list[dict]:
        return await crm_client.fetch_crm_intakes(client, redis, _settings())

    intakes = asyncio.run(_run())
    assert len(intakes) == 1
    assert len(client.get_calls) == 2
    assert len(client.post_calls) == 1


# ---------------------------------------------------------------------------
# upload_file
# ---------------------------------------------------------------------------


def test_upload_file_posts_multipart_and_returns_the_real_url() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[],
        upload_responses=[
            httpx.Response(
                200,
                json={
                    "status": True,
                    "message": "File uploaded successfully",
                    "data": {"url": "https://cdn.example/shabujglobal-website/1_t.pdf"},
                },
                request=httpx.Request("POST", "https://fake-crm.example/api/upload"),
            )
        ],
    )
    redis = FakeRedis()

    async def _run() -> str:
        return await crm_client.upload_file(
            client, redis, _settings(), "transcript.pdf", b"pdf bytes", "application/pdf"
        )

    url = asyncio.run(_run())
    assert url == "https://cdn.example/shabujglobal-website/1_t.pdf"
    assert len(client.upload_calls) == 1
    call = client.upload_calls[0]
    assert call["headers"] == {"Authorization": "Bearer tok"}
    assert call["files"]["file"][0] == "transcript.pdf"
    assert call["files"]["file"][1] == b"pdf bytes"
    assert call["files"]["file"][2] == "application/pdf"


def test_upload_file_raises_crm_upload_rejected_error_on_422() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[],
        upload_responses=[
            httpx.Response(
                422,
                json={"error": "Only PDF, JPG, PNG, DOC, DOCX, XLS, and XLSX files are allowed."},
                request=httpx.Request("POST", "https://fake-crm.example/api/upload"),
            )
        ],
    )
    redis = FakeRedis()

    async def _run() -> None:
        with pytest.raises(crm_client.CrmUploadRejectedError, match="Only PDF"):
            await crm_client.upload_file(
                client, redis, _settings(), "virus.exe", b"x", "application/octet-stream"
            )

    asyncio.run(_run())


def test_upload_file_relogs_in_once_on_401_then_retries() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "fresh-tok"}},
        pages=[],
        upload_responses=[
            httpx.Response(401, json={}, request=httpx.Request("POST", "u")),
            httpx.Response(
                200,
                json={"status": True, "data": {"url": "https://cdn.example/a.pdf"}},
                request=httpx.Request("POST", "u"),
            ),
        ],
    )
    redis = FakeRedis()
    redis.store["crm_api:access_token"] = b"expired-tok"

    async def _run() -> str:
        return await crm_client.upload_file(
            client, redis, _settings(), "a.pdf", b"x", "application/pdf"
        )

    url = asyncio.run(_run())
    assert url == "https://cdn.example/a.pdf"
    assert len(client.upload_calls) == 2
    assert client.upload_calls[0]["headers"] == {"Authorization": "Bearer expired-tok"}
    assert client.upload_calls[1]["headers"] == {"Authorization": "Bearer fresh-tok"}


def test_upload_file_raises_crm_upload_error_when_response_has_no_url() -> None:
    client = _FakeClient(
        login_response={"status": True, "data": {"accessToken": "tok"}},
        pages=[],
        upload_responses=[
            httpx.Response(
                200,
                json={"status": False, "message": "something went wrong"},
                request=httpx.Request("POST", "u"),
            )
        ],
    )
    redis = FakeRedis()

    async def _run() -> None:
        with pytest.raises(crm_client.CrmUploadError, match="something went wrong"):
            await crm_client.upload_file(
                client, redis, _settings(), "a.pdf", b"x", "application/pdf"
            )

    asyncio.run(_run())
