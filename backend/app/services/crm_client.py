"""Real CRM course-export API client (app.shabujglobal.com) -- confirmed
live and its real response shape inspected read-only, 2026-09-26. This is
the OUTBOUND direction: we call THEIR API to pull course data for the
bulk-import pipeline (course_entry_import.py). Strictly read-only --
GET/POST-login only, never a write against their system.

Auth: Sanctum bearer token via POST {base}/login (email+password). The
returned token has NO expiry, so get_token caches it in Redis indefinitely
rather than re-authenticating on every sync -- only re-logs-in on a real
401 (token revoked/rotated on the CRM's own side) via force_refresh=True.

Field mapping (crm_record_to_row) is deliberately NOT 1:1 with the old CSV
columns -- the real CRM record shape is structurally different, confirmed
via a real, read-only test fetch (2026-09-26), not assumed:
  - No reliable campus concept. university.address exists but is free
    text too inconsistent to use programmatically (real sample mixed real
    street addresses, bare city names, a website URL, "TBA", and "Address
    not provided" -- sometimes for the SAME university across different
    course rows). Campus stays blank from CRM, same as the old CSV
    pipeline already did for the ~97% of rows it was blank for; the data
    team fills it in by hand per course.
  - english_requirement is ONE free-text field combining IELTS/TOEFL/
    Pearson/etc, not the CSV's three separate columns -- the whole string
    goes into English Notes; English Test Type/Score stay blank for the
    data team to split out.
  - tuition_fee (the raw numeric field) is UNRELIABLE -- real-confirmed 0
    for every one of University of Strathclyde's 9 real course rows while
    formatted_tuition_fee showed the real, varying amounts for each. The
    amount and currency are both parsed from formatted_tuition_fee
    instead (e.g. "GBP 32,800.00"); currency is also sometimes null on
    the raw field even when formatted_tuition_fee has it.
  - Every CRM course-detail record's own `id` is carried through as
    _crm_course_id, and university.id as _crm_university_id --
    course_entry_import.py matches/updates/detects-removal by these,
    never by (course_name, degree_level) text: real CRM data confirmed
    the same course name can legitimately repeat for one university with
    different fees (Strathclyde again -- several of its 9 rows share a
    name but not a fee).
"""

import re
from collections.abc import Awaitable, Callable

import httpx
from redis.asyncio import Redis

from app.core.config import Settings

# (rows_fetched_so_far, total_rows_reported_by_the_crm_or_None) -- called
# after every page, lets a caller (run_sync_from_crm) report live progress
# to Redis without fetch_crm_courses itself knowing anything about how
# that's surfaced.
ProgressCallback = Callable[[int, int | None], Awaitable[None]]

_TOKEN_KEY = "crm_api:access_token"


class CrmAuthError(Exception):
    pass


class CrmUploadError(Exception):
    pass


class CrmUploadRejectedError(CrmUploadError):
    """The CRM's own file-type allow-list rejected this upload (its 422
    response, e.g. 'Only PDF, JPG, PNG, DOC, DOCX, XLS, and XLSX files are
    allowed.') -- distinct from CrmUploadError so a caller can show this
    specific, actionable reason instead of a generic storage failure."""


async def _login(client: httpx.AsyncClient, settings: Settings) -> str:
    resp = await client.post(
        f"{settings.crm_api_base_url}/login",
        json={"email": settings.crm_api_email, "password": settings.crm_api_password},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("status") or not data.get("data", {}).get("accessToken"):
        raise CrmAuthError(data.get("message", "CRM login failed"))
    return data["data"]["accessToken"]


async def get_token(
    client: httpx.AsyncClient, redis: Redis, settings: Settings, force_refresh: bool = False
) -> str:
    """Cached indefinitely (the CRM's own token has no expiry) -- only
    re-logs-in when force_refresh=True, which the caller sets after a real
    401 from a real course-detail request (token revoked/rotated on the
    CRM's own side, not something we can detect any other way)."""
    if not force_refresh:
        cached = await redis.get(_TOKEN_KEY)
        if cached:
            return cached.decode() if isinstance(cached, bytes) else cached
    token = await _login(client, settings)
    await redis.set(_TOKEN_KEY, token)  # no TTL -- matches the CRM's own no-expiry token
    return token


async def upload_file(
    client: httpx.AsyncClient,
    redis: Redis,
    settings: Settings,
    filename: str,
    data: bytes,
    content_type: str,
) -> str:
    """POSTs to {crm_api_base_url}/upload (multipart, field name "file"),
    returns the real, permanent, publicly-reachable CDN URL the CRM hands
    back. Real contract confirmed live (2026-10-01, one real test PDF,
    deleted after): 200 response shape {"status": true, "data": {"url":
    "https://...digitaloceanspaces.com/shabujglobal-website/<ts>_<name>"}},
    no auth needed to later fetch that url. A 422 means the CRM's own
    file-type allow-list rejected it (PDF/JPG/PNG/DOC/DOCX/XLS/XLSX only)
    -- raised as CrmUploadRejectedError, not retried, since no retry or
    re-login fixes a wrong file type. Same get_token/401-retry-once
    pattern as fetch_crm_courses."""
    token = await get_token(client, redis, settings)
    files = {"file": (filename, data, content_type)}
    resp = await client.post(
        f"{settings.crm_api_base_url}/upload",
        headers={"Authorization": f"Bearer {token}"},
        files=files,
        timeout=60,
    )
    if resp.status_code == 401:
        token = await get_token(client, redis, settings, force_refresh=True)
        resp = await client.post(
            f"{settings.crm_api_base_url}/upload",
            headers={"Authorization": f"Bearer {token}"},
            files=files,
            timeout=60,
        )
    if resp.status_code == 422:
        try:
            detail = resp.json().get("error", "file rejected by CRM")
        except ValueError:
            detail = "file rejected by CRM"
        raise CrmUploadRejectedError(detail)
    resp.raise_for_status()
    body = resp.json()
    url = body.get("data", {}).get("url")
    if not body.get("status") or not url:
        raise CrmUploadError(body.get("message", "CRM upload failed"))
    return url


_CURRENCY_AMOUNT_RE = re.compile(r"^([A-Za-z]{3})\s*([\d,]+(?:\.\d+)?)")


def parse_formatted_tuition(
    formatted: str | None, fallback_amount: object, fallback_currency: object
) -> tuple[str, str]:
    """Returns (amount_str, currency) matching the row-dict shape's
    "Annual Tuition"/"Currency" columns. formatted_tuition_fee (e.g.
    "GBP 32,800.00") is the reliable source -- real-confirmed the raw
    tuition_fee/currency fields can be wrong (0) or null even when this
    one is correct. Falls back to the raw fields only if formatted is
    itself missing."""
    if formatted:
        m = _CURRENCY_AMOUNT_RE.match(formatted.strip())
        if m:
            currency, amount = m.groups()
            return amount.replace(",", ""), currency.upper()
    amount = str(fallback_amount) if fallback_amount not in (None, "") else ""
    currency = str(fallback_currency) if fallback_currency else "GBP"
    return amount, currency


def crm_record_to_row(record: dict) -> dict:
    """Converts one real CRM /course-detail record into the row-dict shape
    course_entry_import.build_fields()/REQUIRED_CSV_COLUMNS expect, plus
    two extra identity keys (_crm_course_id, _crm_university_id) that
    build_groups()/_process_row() read directly -- never treated as
    course-data fields themselves."""
    course = record.get("course") or {}
    university = record.get("university") or {}
    country = record.get("country") or {}
    intake = record.get("intake") or {}

    amount, currency = parse_formatted_tuition(
        record.get("formatted_tuition_fee"),
        record.get("tuition_fee_plain") or record.get("tuition_fee"),
        record.get("currency"),
    )

    return {
        "University": (university.get("name") or "").strip(),
        "Campus": "",
        "Country": (country.get("name") or "").strip(),
        "Course Name": (course.get("name") or "").strip(),
        "Degree Level": (course.get("type") or "").strip(),
        "Currency": currency,
        "Annual Tuition": amount,
        "Intakes": (intake.get("name") or "").strip(),
        "Duration": (record.get("course_duration") or "").strip(),
        "Study Mode": "",
        "Programme Period": "",
        "Academic Requirement": (record.get("academic_requirement") or "").strip(),
        "English Test Type": "",
        "English Min Score": "",
        "English Notes": (record.get("english_requirement") or "").strip(),
        "Country-Specific Requirements": "",
        "Required Documents": "",
        "Additional Requirements": "",
        "Deposit Amount": "",
        "Deposit Notes": "",
        "Scholarship Name": "",
        "Scholarship Eligibility": "",
        "Scholarship Amount": "",
        "University Accommodation": "",
        "Private Accommodation": "",
        "_crm_course_id": str(record.get("id") or ""),
        "_crm_university_id": str(university.get("id") or ""),
    }


_DEFAULT_PAGE_SIZE = 500
_MAX_PAGES = 2000  # safety cap -- ~1M rows at default page size, real total is ~44.6k


async def fetch_crm_courses(
    client: httpx.AsyncClient,
    redis: Redis,
    settings: Settings,
    page_size: int = _DEFAULT_PAGE_SIZE,
    on_progress: ProgressCallback | None = None,
) -> list[dict]:
    """Pulls every INTERNATIONAL-student course from the CRM, paginating
    with the real `total` field the API returns (not a guess) until every
    page is fetched, into one flat list of row-dicts (crm_record_to_row
    applied per record). fetchAll=true is REQUIRED on every request --
    without it the CRM silently scopes results to "records created by
    this login user" instead of the full dataset (confirmed in the CRM's
    own docs) -- a real, easy-to-miss data-completeness bug if ever
    dropped, so it's hardcoded here, never optional.

    studentType=international is hardcoded too (product decision
    2026-09-26: this system is for international-student advising; local-
    student records are out of scope for now and would otherwise collide
    with international ones under the same course_name -- see
    docs/roadmap.md for the "local student" decision still pending).

    on_progress, if given, is awaited after every real page fetch with
    (rows_fetched_so_far, total_or_None) -- run_sync_from_crm uses this to
    push live progress into Redis so the admin UI can show a real bar
    instead of an indefinite spinner for what can be a multi-minute pull."""
    token = await get_token(client, redis, settings)
    rows: list[dict] = []
    page = 1
    while page <= _MAX_PAGES:
        resp = await client.get(
            f"{settings.crm_api_base_url}/course-detail",
            params={
                "fetchAll": "true",
                "perPage": page_size,
                "page": page,
                "studentType": "international",
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if resp.status_code == 401:
            # Cached token stopped working (revoked/rotated CRM-side) --
            # one real re-login, then retry this exact page once.
            token = await get_token(client, redis, settings, force_refresh=True)
            resp = await client.get(
                f"{settings.crm_api_base_url}/course-detail",
                params={
                    "fetchAll": "true",
                    "perPage": page_size,
                    "page": page,
                    "studentType": "international",
                },
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
        resp.raise_for_status()
        data = resp.json()
        records = data.get("data") or []
        rows.extend(crm_record_to_row(r) for r in records)
        total = data.get("total")
        if on_progress is not None:
            await on_progress(len(rows), total)
        if not records or (total is not None and page * page_size >= total):
            break
        page += 1
    return rows
