"""Bulk course-entry import, sourced from the real, live CRM course-detail
API (app.shabujglobal.com -- see app/services/crm_client.py, strictly
read-only). Originally built against a one-off ~44.5k-row CSV backfill
("Course Data.csv") and a dummy stand-in API; both are gone now that the
real CRM integration is live (2026-09-26) -- this module's internal
row-dict/CSV-bytes shape is kept as the shared internal format between
crm_client.fetch_crm_courses() and the rest of this pipeline (grouping,
mapping, validate/commit), not because CSV upload is still a feature.

Flow, driving app/api/routes/course_entry_import.py:
  1. create_session_from_crm(settings) -- pulls every international-
     student course from the real CRM, groups rows by CRM university.id
     (see group_key), saves the row data to a temp file in the same
     CSV-bytes shape create_session() always used (NOT Redis -- too large
     to duplicate into Redis per session), stores only session metadata
     (path, row/group counts) in Redis.
  2. get_mapping/update_mapping -- the (University, Campus) ->
     master_university_id decisions. PERSISTENT in Postgres
     (course_import_university_mapping table), deliberately NOT
     session-scoped: a manual mapping decision must survive forever,
     independent of any one import session or CSV file, so a repeat CSV
     import or a future CRM sync never re-asks an admin a question they
     already answered. Never automatic/fuzzy -- every first-time decision
     is a real human picking from the real university list; only the
     REMEMBERING of that decision is automatic.
  3. validate_session -- dry run: builds+validates a CourseEntryFields per
     row using the current mapping, checks for an existing course under
     the same (course_name, degree_level) key, returns aggregate counts +
     a capped sample of each outcome. Never writes.
  4. commit_session -- re-runs the same per-row logic and actually
     applies every row that isn't a no-op: inserts new courses (tagged
     source='crm' so course_entries.py's removal-detection flow can find
     them later), and for a row matching an EXISTING course, auto-updates
     only the fields this row actually supplies non-blank values for
     (merge_course_fields) -- a blank/missing value in this row NEVER
     erases a value already on file, whether that value came from a
     manual data-team edit or an earlier import. Meant to run as a
     FastAPI background task, not inline in the request, since a real run
     is many thousands of sequential awaited DB calls; progress is polled
     via Redis (get_commit_status), same shape as upload_status.py.
     Naturally idempotent across retries: a row already applied shows up
     as skipped_duplicate_in_db/unchanged on any later commit_session
     call for the same session, since the dedup/merge check is a real DB
     read, not a local marker.

Every column confirmed 100% blank across the real CSV -- Intake Deadline,
Programme Period, Country-Specific Requirements, Required Documents,
Additional Requirements, Deposit Amount/Notes, Scholarship
Name/Eligibility/Amount, University/Private Accommodation, Application/
Scholarship/Deposit/CAS Deadline, Induction/Course Start/Latest Arrival
Date -- is left at its CourseEntryFields default (None / []) for every
row. Re-check the source data before adding mapping logic for those
columns.
"""

import csv
import io
import json
import logging
import tempfile
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import course_entry_scrape_push, course_import_lock, crm_client, pdf_sources
from app.services.course_entries import (
    Accommodation,
    CourseDetails,
    CourseEntry,
    CourseEntryFields,
    Enrolment,
    EntryRequirements,
    Fees,
    ImportantDates,
    Scholarship,
    create_course_entry,
    dedup_key,
    delete_crm_sourced_entries_by_crm_university_id,
    list_course_entries,
    list_entries_needing_scrape_push,
    sync_crm_seen,
    update_course_entry,
)

logger = logging.getLogger(__name__)

# Generous -- manually mapping 300+ (university, campus) groups through the
# UI can span well beyond a single sitting; self-expiring is still a safety
# net against Redis accumulating abandoned sessions forever, not a real
# attempt to bound how long an admin takes.
SESSION_TTL_SECONDS = 24 * 60 * 60

_UPLOAD_DIR = Path(tempfile.gettempdir()) / "course_entry_imports"

REQUIRED_CSV_COLUMNS = {
    "University",
    "Campus",
    "Country",
    "Course Name",
    "Degree Level",
    "Currency",
    "Annual Tuition",
    "Intakes",
}


class InvalidCsvError(Exception):
    def __init__(self, missing_columns: set[str]) -> None:
        super().__init__(f"CSV is missing required column(s): {sorted(missing_columns)}")
        self.missing_columns = missing_columns


class SessionNotFoundError(Exception):
    def __init__(self, session_id: str) -> None:
        super().__init__(f"import session {session_id!r} not found (expired or never existed)")
        self.session_id = session_id


# ---------------------------------------------------------------------------
# Pure row-level logic -- ported 1:1 from the verified one-off scripts.
# ---------------------------------------------------------------------------

# Spelling/casing variants seen in the real CSV for the SAME degree level --
# never a semantic guess (e.g. "Graduate" is left distinct from
# "Postgraduate" since the source mixes UK/US usage and this can't tell
# which the data team meant).
DEGREE_LEVEL_CANONICAL = {
    "phd": "PhD",
    "postgraduate": "Postgraduate",
    "post graduate": "Postgraduate",
    "post-graduate": "Postgraduate",
    "post graduation": "Postgraduate",
    "graduate": "Graduate",
    "undergraduate": "Undergraduate",
    "foundation": "Foundation",
    "foundation pathway": "Foundation (Pathway)",
    "foundation (pathway)": "Foundation (Pathway)",
    "international year one (pathway)": "International Year One (Pathway)",
}


class RowSkipped(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def normalize_degree_level(raw: str) -> tuple[str, bool]:
    key = raw.strip().lower()
    if key in DEGREE_LEVEL_CANONICAL:
        return DEGREE_LEVEL_CANONICAL[key], True
    return raw.strip(), False


def split_list(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    parts = [p.strip() for chunk in raw.split(";") for p in chunk.split(",")]
    return [p for p in parts if p]


def truncate(value: str, max_length: int, field_name: str, flags: list[str]) -> str:
    """CourseEntryFields caps several free-text fields (same caps the manual
    admin form is bound by) shorter than this CSV's real data goes -- most
    commonly Academic Requirement (1000) and English Notes (500). Silently
    dropping those rows would throw away ~28% of a real import, so the tail
    is cut and flagged instead of rejecting the row; a flagged row can be
    hand-edited afterward in the existing course-entry admin form."""
    value = value.strip()
    if len(value) <= max_length:
        return value
    flags.append(f"truncated_{field_name}:{len(value)}->{max_length}")
    return value[:max_length]


async def _frankfurter_rate(client: httpx.AsyncClient, currency: str) -> float | None:
    resp = await client.get(
        "https://api.frankfurter.app/latest",
        params={"from": currency, "to": "GBP"},
        timeout=10,
        follow_redirects=True,
    )
    if resp.status_code != 200:
        return None
    return resp.json()["rates"]["GBP"]


async def _open_er_api_rate(client: httpx.AsyncClient, currency: str) -> float | None:
    # Frankfurter is ECB-reference-rate-only and real-confirmed to 404 on
    # AED and GEL (95 + 22 rows in the real CSV) -- this covers those.
    resp = await client.get(f"https://open.er-api.com/v6/latest/{currency}", timeout=10)
    data = resp.json()
    if data.get("result") != "success":
        return None
    return data["rates"]["GBP"]


async def get_gbp_rate(client: httpx.AsyncClient, currency: str, cache: dict[str, float]) -> float:
    """1 unit of `currency` in GBP, live (frankfurter.dev, falling back to
    open.er-api.com for currencies it doesn't cover). `cache` is shared
    across one validate/commit run -- at most ~9 distinct non-GBP
    currencies in the real CSV, so at most ~9 real HTTP calls regardless of
    row count."""
    currency = currency.upper()
    if currency not in cache:
        rate = await _frankfurter_rate(client, currency) or await _open_er_api_rate(
            client, currency
        )
        if rate is None:
            raise ValueError(f"no FX rate available for {currency!r} from either source")
        cache[currency] = rate
    return cache[currency]


async def to_gbp_amount(
    client: httpx.AsyncClient, raw_amount: str, currency: str, cache: dict[str, float]
) -> int | None:
    raw_amount = (raw_amount or "").strip()
    if not raw_amount:
        return None
    try:
        amount = float(raw_amount)
    except ValueError:
        return None
    if not currency or currency.upper() == "GBP":
        return round(amount)
    return round(amount * await get_gbp_rate(client, currency, cache))


def scholarship_amount_text(row: dict) -> str:
    # String field (unlike tuition_annual_gbp/deposit_amount_gbp) -- kept in
    # its original currency, with the currency code appended, rather than
    # converted, per the explicit decision that only numeric-only fields
    # get GBP-converted.
    amount = (row.get("Scholarship Amount") or "").strip()
    currency = (row.get("Currency") or "").strip()
    if amount and currency:
        return f"{amount} {currency}"
    return amount


async def build_fields(
    row: dict, flags: list[str], client: httpx.AsyncClient, fx_cache: dict[str, float]
) -> CourseEntryFields:
    course_name = (row.get("Course Name") or "").strip()
    if not course_name:
        raise RowSkipped("empty_course_name")

    raw_degree_level = row.get("Degree Level") or ""
    degree_level, recognized = normalize_degree_level(raw_degree_level)
    if not degree_level:
        raise RowSkipped("empty_degree_level")
    if not recognized:
        flags.append(f"unrecognized_degree_level:{raw_degree_level!r}")

    intakes = split_list(row.get("Intakes") or "") or ["Not specified"]
    currency = (row.get("Currency") or "").strip()

    tuition = await to_gbp_amount(client, row.get("Annual Tuition") or "", currency, fx_cache)
    if tuition is None:
        tuition = 0
    if currency and currency.upper() != "GBP":
        flags.append(f"converted_from:{currency}")

    deposit = await to_gbp_amount(client, row.get("Deposit Amount") or "", currency, fx_cache)

    english_score_raw = (row.get("English Min Score") or "").strip()
    english_score = float(english_score_raw) if english_score_raw else None

    scholarship_name = (row.get("Scholarship Name") or "").strip()

    def t(raw: str | None, max_length: int, field_name: str) -> str:
        return truncate(raw or "", max_length, field_name, flags)

    def t_or_none(raw: str | None, max_length: int, field_name: str) -> str | None:
        return t(raw, max_length, field_name) or None

    def t_required(raw: str | None, max_length: int, field_name: str) -> str:
        """For fields the admin form itself requires non-blank
        (duration/study_mode/academic) -- if the CRM genuinely has no
        data for one, "N/A" stands in rather than leaving a blank string
        (which no manual edit of this course could ever legitimately
        happen upon again through the form's own required-field rule,
        and would otherwise read as literally never-reviewed forever).
        Never applied to campus (deliberately left blank for the data
        team -- CRM has no reliable campus data at all, see
        crm_client.py) or programme_period (genuinely optional)."""
        value = t(raw, max_length, field_name)
        if not value:
            flags.append(f"no_crm_data:{field_name}")
        return value or "N/A"

    return CourseEntryFields(
        course_details=CourseDetails(
            course_name=t(course_name, 255, "course_name"),
            degree_level=t(degree_level, 100, "degree_level"),
            duration=t_required(row.get("Duration"), 255, "duration"),
            intakes=intakes,
            study_mode=t_required(row.get("Study Mode"), 100, "study_mode"),
            campus=t(row.get("Campus"), 255, "campus"),
            programme_period=t(row.get("Programme Period"), 255, "programme_period"),
        ),
        entry_requirements=EntryRequirements(
            academic=t_required(row.get("Academic Requirement"), 1000, "academic"),
            english_test_type=t_or_none(row.get("English Test Type"), 20, "english_test_type"),
            english_min_score=english_score,
            english_notes=t_or_none(row.get("English Notes"), 500, "english_notes"),
            country_specific_requirements=t_or_none(
                row.get("Country-Specific Requirements"), 2000, "country_specific_requirements"
            ),
            required_documents=split_list(row.get("Required Documents") or ""),
            additional_requirements=t_or_none(
                row.get("Additional Requirements"), 2000, "additional_requirements"
            ),
        ),
        fees=Fees(
            tuition_annual_gbp=tuition,
            deposit_amount_gbp=deposit,
            deposit_notes=t_or_none(row.get("Deposit Notes"), 500, "deposit_notes"),
        ),
        scholarships=(
            [
                Scholarship(
                    name=t(scholarship_name, 255, "scholarship_name"),
                    eligibility=t(
                        row.get("Scholarship Eligibility"), 2000, "scholarship_eligibility"
                    ),
                    amount=t(scholarship_amount_text(row), 255, "scholarship_amount"),
                )
            ]
            if scholarship_name
            else []
        ),
        accommodation=Accommodation(
            university_accommodation=t_or_none(
                row.get("University Accommodation"), 2000, "university_accommodation"
            ),
            private_accommodation=t_or_none(
                row.get("Private Accommodation"), 2000, "private_accommodation"
            ),
        ),
        important_dates=ImportantDates(),
        enrolment=Enrolment(),
    )


# ---------------------------------------------------------------------------
# CSV parsing / grouping
# ---------------------------------------------------------------------------


def group_key(university: str, campus: str, crm_university_id: str = "") -> str:
    """CRM-derived rows (crm_university_id non-empty, real CRM record's own
    university.id) group/map by that stable numeric id alone -- verified
    the real CRM does NOT model campuses as separate ids at all (a
    multi-campus-like university such as Strathclyde shares one
    university.id across every one of its course rows), so campus adds no
    disambiguating information there. Falls back to the old
    "{name}||{campus}" string key only for rows with no CRM university id
    (manually-entered or legacy pre-real-CRM data) -- vestigial now that
    CSV upload is gone, kept for robustness."""
    if crm_university_id:
        return f"crm:{crm_university_id}"
    return f"{university}||{campus}"


def parse_rows(csv_bytes: bytes) -> list[dict]:
    text = csv_bytes.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise InvalidCsvError(REQUIRED_CSV_COLUMNS)
    missing = REQUIRED_CSV_COLUMNS - set(reader.fieldnames)
    if missing:
        raise InvalidCsvError(missing)
    return list(reader)


class ImportGroup(BaseModel):
    key: str
    university: str
    campus: str
    country: str
    course_count: int


def build_groups(rows: list[dict]) -> list[ImportGroup]:
    """One entry per distinct mapping-group (CRM university.id when the
    row has one, else the legacy (University, Campus) pair), largest (most
    courses riding on this one mapping decision) first."""
    groups: dict[str, ImportGroup] = {}
    for row in rows:
        university = (row.get("University") or "").strip()
        if not university:
            continue
        campus = (row.get("Campus") or "").strip()
        crm_university_id = (row.get("_crm_university_id") or "").strip()
        key = group_key(university, campus, crm_university_id)
        if key not in groups:
            groups[key] = ImportGroup(
                key=key,
                university=university,
                campus=campus,
                country=(row.get("Country") or "").strip(),
                course_count=0,
            )
        groups[key].course_count += 1
    return sorted(groups.values(), key=lambda g: -g.course_count)


# ---------------------------------------------------------------------------
# Session persistence (Redis metadata + temp-file CSV)
# ---------------------------------------------------------------------------


class ImportSession(BaseModel):
    session_id: str
    filename: str
    total_rows: int
    groups: list[ImportGroup]


def _session_key(session_id: str) -> str:
    return f"course_import_session:{session_id}"


def _commit_key(session_id: str) -> str:
    return f"course_import_commit:{session_id}"


async def _load_session_record(redis: Redis, session_id: str) -> dict:
    raw = await redis.get(_session_key(session_id))
    if raw is None:
        raise SessionNotFoundError(session_id)
    return json.loads(raw)


def _load_rows(csv_path: str) -> list[dict]:
    return parse_rows(Path(csv_path).read_bytes())


async def create_session(redis: Redis, filename: str, csv_bytes: bytes) -> ImportSession:
    rows = parse_rows(csv_bytes)  # raises InvalidCsvError before anything is persisted
    groups = build_groups(rows)

    session_id = f"imp-{uuid.uuid4().hex[:12]}"
    _UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = _UPLOAD_DIR / f"{session_id}.csv"
    csv_path.write_bytes(csv_bytes)

    record = {
        "session_id": session_id,
        "filename": filename,
        "csv_path": str(csv_path),
        "total_rows": len(rows),
        "groups": [g.model_dump() for g in groups],
    }
    await redis.set(_session_key(session_id), json.dumps(record), ex=SESSION_TTL_SECONDS)
    return ImportSession(
        session_id=session_id, filename=filename, total_rows=len(rows), groups=groups
    )


async def get_session(redis: Redis, session_id: str) -> ImportSession:
    record = await _load_session_record(redis, session_id)
    return ImportSession(
        session_id=record["session_id"],
        filename=record["filename"],
        total_rows=record["total_rows"],
        groups=[ImportGroup(**g) for g in record["groups"]],
    )


def _rows_to_csv_bytes(rows: list[dict]) -> bytes:
    """Round-trips fetched CRM rows back into the same CSV-bytes shape
    create_session() already knows how to persist/parse -- every
    downstream step (grouping, build_fields, validate/commit) stays
    identical regardless of whether the source was a CRM API pull or (in
    the pre-CRM era) an uploaded file. crm_client.crm_record_to_row's two
    extra identity columns (_crm_course_id, _crm_university_id) round-trip
    through the CSV like any other column -- build_fields() ignores them,
    build_groups()/_process_row() read them directly."""
    if not rows:
        return (",".join(sorted(REQUIRED_CSV_COLUMNS)) + "\n").encode("utf-8")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


async def create_session_from_crm(
    redis: Redis, client: httpx.AsyncClient, settings: Settings
) -> ImportSession:
    """Real, read-only pull from https://app.shabujglobal.com/api --
    strictly GET course-detail (+ the one login POST) -- see
    app/services/crm_client.py's module docstring. Never writes anything
    to that API. Synchronous (awaited inline) -- kept for tests/scripts;
    the real admin-UI "Sync from CRM" button goes through
    start_sync_from_crm/run_sync_from_crm below instead, since a real
    ~44.5k-row pull is tens of paginated HTTP calls, too slow to hold an
    HTTP request (and the requesting browser tab) open for."""
    rows = await crm_client.fetch_crm_courses(client, redis, settings)
    return await create_session(redis, "crm-sync.csv", _rows_to_csv_bytes(rows))


# ---------------------------------------------------------------------------
# Background CRM sync (real fix, 2026-09-27, for a real concern raised
# after the first CRM-integration pass shipped: create_session_from_crm
# above ran INLINE in the HTTP request/response cycle -- for a real
# ~44.5k-row catalog that's dozens of sequential paginated CRM calls, easily
# minutes long, held open behind one browser fetch() with only a spinner.
# Closing the tab (or a flaky connection) would abort that fetch client-side
# with no way to know whether the pull kept running server-side or was lost;
# either way the UI had no way to resume or show real progress. Same fix
# shape as commit_session already uses (a FastAPI BackgroundTask + Redis-
# polled status, see CommitStatus above) -- survives the request/tab
# entirely, this is a real background task, NOT Celery (no queue/worker
# infra needed for a single admin-triggered pull; see worker.py for what
# actually does run on Celery in this codebase -- the scrape/cutover tasks).
# ---------------------------------------------------------------------------


class SyncStatus(BaseModel):
    sync_id: str = ""
    status: Literal["not_started", "processing", "done", "failed"] = "not_started"
    fetched_rows: int = 0
    total_rows: int | None = None
    session_id: str | None = None
    error: str | None = None


class IntakeOption(BaseModel):
    """One real CRM intake (crm_client.fetch_crm_intakes) -- id is what a
    sync request actually filters by, name/is_open are for the picker UI.
    is_open mirrors the CRM's own "status" flag (real data: every 2025
    intake is status=false, current/upcoming ones are true) -- shown, not
    hidden, since an admin may deliberately want a closed/past intake."""

    id: int
    name: str
    is_open: bool


async def list_crm_intakes(redis: Redis, settings: Settings) -> list[IntakeOption]:
    async with httpx.AsyncClient() as client:
        raw = await crm_client.fetch_crm_intakes(client, redis, settings)
    return [
        IntakeOption(id=item["id"], name=item["name"], is_open=bool(item.get("status")))
        for item in raw
        if item.get("id") is not None and item.get("name")
    ]


def _sync_status_key(sync_id: str) -> str:
    return f"course_import_sync_status:{sync_id}"


async def get_sync_status(redis: Redis, sync_id: str) -> SyncStatus:
    raw = await redis.get(_sync_status_key(sync_id))
    if raw is None:
        return SyncStatus(sync_id=sync_id)
    return SyncStatus(**json.loads(raw))


async def _set_sync_status(redis: Redis, sync_id: str, status: SyncStatus) -> None:
    status = status.model_copy(update={"sync_id": sync_id})
    await redis.set(_sync_status_key(sync_id), status.model_dump_json(), ex=SESSION_TTL_SECONDS)


async def start_sync_from_crm(redis: Redis, sync_id: str) -> SyncStatus:
    """Seeds the initial "processing" status BEFORE the background task is
    scheduled, so a client that polls immediately after the 202 response
    never sees a false not_started/404 gap. Returns it so the route can
    hand sync_id straight back to the caller -- the client has no other
    way to learn the id the server just generated for it."""
    status = SyncStatus(sync_id=sync_id, status="processing")
    await _set_sync_status(redis, sync_id, status)
    return status


async def run_sync_from_crm(
    redis: Redis, settings: Settings, sync_id: str, intake_ids: list[int] | None = None
) -> None:
    """The actual background task (see module comment above). Idempotent
    to poll, not to re-run: a real page-fetch failure marks status=failed
    with the real error, and the admin UI's Retry just starts a brand new
    sync_id -- there's no partial state here worth resuming (unlike
    commit_session, this step never writes to our own course entries).

    intake_ids, if given, scopes the pull to just those real CRM intakes
    (see crm_client.fetch_crm_courses' own docstring) -- None pulls
    everything, the original behavior."""
    try:
        async with httpx.AsyncClient() as client:

            async def on_progress(fetched: int, total: int | None) -> None:
                await _set_sync_status(
                    redis,
                    sync_id,
                    SyncStatus(status="processing", fetched_rows=fetched, total_rows=total),
                )

            rows = await crm_client.fetch_crm_courses(
                client, redis, settings, on_progress=on_progress, intake_ids=intake_ids
            )
        session = await create_session(redis, "crm-sync.csv", _rows_to_csv_bytes(rows))
    except Exception as exc:  # noqa: BLE001 -- last-resort: never leave "processing" stuck forever
        await _set_sync_status(redis, sync_id, SyncStatus(status="failed", error=repr(exc)))
        return
    await _set_sync_status(
        redis,
        sync_id,
        SyncStatus(
            status="done",
            fetched_rows=len(rows),
            total_rows=len(rows),
            session_id=session.session_id,
        ),
    )


# ---------------------------------------------------------------------------
# University mapping -- persistent (course_import_university_mapping table,
# migration 3b71a5aeebdb), deliberately NOT session-scoped. See the module
# docstring for why: a manual mapping decision must survive forever,
# independent of any one import session, so a repeat CSV import or a future
# CRM sync never re-asks an admin a question they already answered.
# ---------------------------------------------------------------------------


class MappingEntry(BaseModel):
    master_university_id: str | None = None
    university_name: str | None = None
    skipped: bool = False


_SELECT_ALL_MAPPINGS = text("""
    SELECT source_key, master_university_id, university_name, skipped
    FROM course_import_university_mapping
    """)

_UPSERT_MAPPING = text("""
    INSERT INTO course_import_university_mapping
        (source_key, master_university_id, university_name, skipped, updated_at)
    VALUES (:source_key, :master_university_id, :university_name, :skipped, CURRENT_TIMESTAMP)
    ON CONFLICT (source_key) DO UPDATE SET
        master_university_id = EXCLUDED.master_university_id,
        university_name = EXCLUDED.university_name,
        skipped = EXCLUDED.skipped,
        updated_at = CURRENT_TIMESTAMP
    """)


async def get_mapping(engine: AsyncEngine) -> dict[str, MappingEntry]:
    """Every mapping decision ever made, across every session and CSV/CRM
    source -- there is only ever one global mapping table, not one per
    session. ~300-400 rows in practice, cheap to fetch whole."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_ALL_MAPPINGS)).all()
    return {
        row.source_key: MappingEntry(
            master_university_id=row.master_university_id,
            university_name=row.university_name,
            skipped=row.skipped,
        )
        for row in rows
    }


def _parse_crm_university_id(source_key: str) -> int | None:
    """group_key() produces "crm:<id>" for every CRM-derived group (see its
    own docstring) -- recovers the real numeric CRM university id from
    that, or None for the legacy "{name}||{campus}" fallback key shape,
    which was never CRM-derived and has no such id to speak of."""
    if source_key.startswith("crm:") and source_key[4:].isdigit():
        return int(source_key[4:])
    return None


async def update_mapping(
    engine: AsyncEngine,
    updates: dict[str, MappingEntry],
    settings: Settings | None = None,
    redis: Redis | None = None,
) -> dict[str, MappingEntry]:
    """Upserts `updates` into the persistent table and returns the FULL
    current mapping afterward (not just what was just written) -- the UI
    can save one group's pick at a time or a batch, and always gets back
    the complete picture, same contract callers had with the old
    session-scoped version.

    Real incident this also fixes (2026-09-27): re-mapping a group AWAY
    from a university it was previously mapped to never used to touch
    anything already imported under that old mapping -- if the old
    mapping had been wrong and already committed, those courses just sat
    there, permanently mis-attributed, with no reliable way to find
    exactly which ones came from this CRM group (crm_university_id,
    migration dceef5764d14, exists precisely to answer that). Now, every
    `updates` entry whose master_university_id actually CHANGES from what
    it was before triggers deleting every crm-sourced course tagged with
    that CRM university id, wherever it's currently sitting -- a fresh
    sync/commit under the corrected mapping recreates them properly.
    Manually-created entries (crm_university_id always NULL) are never
    matched by this, so they're never at risk. `settings`/`redis` are
    optional so this stays callable without them (tests, scripts) --
    without them, the pushed_pdf_source_id cascade below is skipped,
    which only matters for the deprecated push-to-scrape flow."""
    before = await get_mapping(engine)
    async with engine.begin() as conn:
        for source_key, entry in updates.items():
            await conn.execute(
                _UPSERT_MAPPING,
                {
                    "source_key": source_key,
                    "master_university_id": entry.master_university_id,
                    "university_name": entry.university_name,
                    "skipped": entry.skipped,
                },
            )

    for source_key, entry in updates.items():
        old = before.get(source_key)
        crm_university_id = _parse_crm_university_id(source_key)
        if (
            crm_university_id is None
            or old is None
            or not old.master_university_id
            or old.master_university_id == entry.master_university_id
        ):
            continue
        deleted = await delete_crm_sourced_entries_by_crm_university_id(engine, crm_university_id)
        if settings is not None and redis is not None:
            for stale_entry in deleted:
                if stale_entry.pushed_pdf_source_id is None:
                    continue
                try:
                    await pdf_sources.flag_pdf_removed(
                        engine,
                        settings,
                        redis,
                        stale_entry.master_university_id,
                        stale_entry.pushed_pdf_source_id,
                    )
                except pdf_sources.PdfNotFoundError:
                    pass  # already removed some other way -- nothing to cascade

    return await get_mapping(engine)


# ---------------------------------------------------------------------------
# Shared per-row processing for validate_session / commit_session
# ---------------------------------------------------------------------------


class RowOutcome(BaseModel):
    row_index: int
    course_name: str
    university: str
    # Defaults to "" -- _process_row builds this incrementally (identity
    # fields first, `outcome` filled in once the row's fate is decided), so
    # every intermediate field needs a valid default, not just the ones the
    # caller happens to see.
    outcome: str = ""
    flags: list[str] = Field(default_factory=list)
    error: str | None = None
    entry_id: int | None = None


def _merged(name: str, old_value: object, new_value: object, changed: list[str]) -> object:
    if new_value != old_value:
        changed.append(name)
    return new_value


def _str_or_old(old: str, new: str) -> str:
    # "N/A" is build_fields' own synthetic placeholder for a required
    # field the CRM genuinely had no data for (see t_required) -- never a
    # real fact, so it must never override a real value a human (or an
    # earlier sync with better source data) already put on file, exactly
    # like tuition_annual_gbp's own 0-sentinel below never overrides a
    # real amount.
    if not new.strip() or new.strip() == "N/A":
        return old
    return new


def _opt_or_old(old: object | None, new: object | None) -> object | None:
    return new if new not in (None, "") else old


def _list_or_old(old: list, new: list) -> list:
    return new if new else old


def merge_course_fields(
    old: CourseEntryFields, new: CourseEntryFields
) -> tuple[CourseEntryFields, list[str]]:
    """Blank-safe merge for the update-in-place path (commit_session's
    "this row matches an existing course" case): a new row's blank/missing
    value NEVER erases something already on file, whether that value came
    from a manual data-team edit or an earlier import -- only a real,
    non-blank new value overrides. tuition_annual_gbp is a special case:
    0 is build_fields' own "no data" sentinel for a blank CSV/CRM cell
    (see build_fields), not a real fact, so a new 0 never overrides an
    existing non-zero tuition. intakes' sentinel is ["Not specified"],
    same reasoning. Returns (merged, changed_field_names) -- an empty
    changed_field_names means "unchanged", never call update_course_entry
    for that case.
    """
    changed: list[str] = []
    cd_old, cd_new = old.course_details, new.course_details
    course_details = CourseDetails(
        course_name=cd_old.course_name,  # identity, never touched by merge
        degree_level=cd_old.degree_level,  # identity, never touched by merge
        duration=_merged(
            "duration", cd_old.duration, _str_or_old(cd_old.duration, cd_new.duration), changed
        ),
        intakes=_merged(
            "intakes",
            cd_old.intakes,
            cd_new.intakes if cd_new.intakes != ["Not specified"] else cd_old.intakes,
            changed,
        ),
        study_mode=_merged(
            "study_mode",
            cd_old.study_mode,
            _str_or_old(cd_old.study_mode, cd_new.study_mode),
            changed,
        ),
        campus=_merged("campus", cd_old.campus, _str_or_old(cd_old.campus, cd_new.campus), changed),
        programme_period=_merged(
            "programme_period",
            cd_old.programme_period,
            _str_or_old(cd_old.programme_period, cd_new.programme_period),
            changed,
        ),
    )

    er_old, er_new = old.entry_requirements, new.entry_requirements
    entry_requirements = EntryRequirements(
        academic=_merged(
            "academic", er_old.academic, _str_or_old(er_old.academic, er_new.academic), changed
        ),
        english_test_type=_merged(
            "english_test_type",
            er_old.english_test_type,
            _opt_or_old(er_old.english_test_type, er_new.english_test_type),
            changed,
        ),
        english_min_score=_merged(
            "english_min_score",
            er_old.english_min_score,
            _opt_or_old(er_old.english_min_score, er_new.english_min_score),
            changed,
        ),
        english_notes=_merged(
            "english_notes",
            er_old.english_notes,
            _opt_or_old(er_old.english_notes, er_new.english_notes),
            changed,
        ),
        country_specific_requirements=_merged(
            "country_specific_requirements",
            er_old.country_specific_requirements,
            _opt_or_old(er_old.country_specific_requirements, er_new.country_specific_requirements),
            changed,
        ),
        required_documents=_merged(
            "required_documents",
            er_old.required_documents,
            _list_or_old(er_old.required_documents, er_new.required_documents),
            changed,
        ),
        additional_requirements=_merged(
            "additional_requirements",
            er_old.additional_requirements,
            _opt_or_old(er_old.additional_requirements, er_new.additional_requirements),
            changed,
        ),
    )

    f_old, f_new = old.fees, new.fees
    fees = Fees(
        tuition_annual_gbp=_merged(
            "tuition_annual_gbp",
            f_old.tuition_annual_gbp,
            f_new.tuition_annual_gbp if f_new.tuition_annual_gbp else f_old.tuition_annual_gbp,
            changed,
        ),
        deposit_amount_gbp=_merged(
            "deposit_amount_gbp",
            f_old.deposit_amount_gbp,
            _opt_or_old(f_old.deposit_amount_gbp, f_new.deposit_amount_gbp),
            changed,
        ),
        deposit_notes=_merged(
            "deposit_notes",
            f_old.deposit_notes,
            _opt_or_old(f_old.deposit_notes, f_new.deposit_notes),
            changed,
        ),
    )

    scholarships = _merged(
        "scholarships", old.scholarships, _list_or_old(old.scholarships, new.scholarships), changed
    )

    a_old, a_new = old.accommodation, new.accommodation
    accommodation = Accommodation(
        university_accommodation=_merged(
            "university_accommodation",
            a_old.university_accommodation,
            _opt_or_old(a_old.university_accommodation, a_new.university_accommodation),
            changed,
        ),
        private_accommodation=_merged(
            "private_accommodation",
            a_old.private_accommodation,
            _opt_or_old(a_old.private_accommodation, a_new.private_accommodation),
            changed,
        ),
    )

    return (
        CourseEntryFields(
            course_details=course_details,
            entry_requirements=entry_requirements,
            fees=fees,
            scholarships=scholarships,
            # A manual-only confirmation flag (CourseEntryForm, never
            # build_fields) -- CRM has no concept of it at all, so a sync
            # must never reset an already-confirmed "no scholarship" back
            # to False.
            no_scholarship=old.no_scholarship,
            accommodation=accommodation,
            # Never present in the CSV/CRM shape at all (module docstring) --
            # nothing to merge, always keep whatever's on file.
            important_dates=old.important_dates,
            enrolment=old.enrolment,
        ),
        changed,
    )


class _EntryIndex:
    """Per-university lookup of existing course entries, two ways: by real
    CRM crm_course_id (primary identity for any row carrying one -- real
    CRM data confirmed the same course name can legitimately repeat for
    one university with different fees, e.g. Strathclyde, so name-based
    matching alone would misidentify which row is "the same course"), and
    by dedup_key (fallback, for rows with no crm_course_id at all --
    manually-entered data or legacy pre-real-CRM rows)."""

    def __init__(self, entries: list[CourseEntry]) -> None:
        self.by_crm_id: dict[int, CourseEntry] = {
            e.crm_course_id: e for e in entries if e.crm_course_id is not None
        }
        self.by_key: dict[tuple[str, str], CourseEntry] = {
            dedup_key(e.course_name, e.degree_level): e for e in entries
        }

    def find(self, crm_course_id: int | None, key: tuple[str, str]) -> CourseEntry | None:
        if crm_course_id is not None:
            return self.by_crm_id.get(crm_course_id)
        return self.by_key.get(key)

    def put(self, entry: CourseEntry, crm_course_id: int | None) -> None:
        if crm_course_id is not None:
            self.by_crm_id[crm_course_id] = entry
        self.by_key[dedup_key(entry.course_name, entry.degree_level)] = entry


async def _process_row(
    row: dict,
    row_index: int,
    mapping: dict[str, MappingEntry],
    engine: AsyncEngine,
    client: httpx.AsyncClient,
    fx_cache: dict[str, float],
    existing_entries_cache: dict[str, _EntryIndex],
    seen_identity_cache: dict[str, set[object]],
    seen_crm_ids_cache: dict[str, set[int]],
    commit: bool,
) -> RowOutcome:
    university = (row.get("University") or "").strip()
    campus = (row.get("Campus") or "").strip()
    crm_university_id = (row.get("_crm_university_id") or "").strip()
    crm_university_id_int = int(crm_university_id) if crm_university_id.isdigit() else None
    crm_course_id_raw = (row.get("_crm_course_id") or "").strip()
    crm_course_id = int(crm_course_id_raw) if crm_course_id_raw.isdigit() else None
    outcome = RowOutcome(
        row_index=row_index, course_name=row.get("Course Name") or "", university=university
    )

    mapped = mapping.get(group_key(university, campus, crm_university_id))
    if not university:
        outcome.outcome = "skipped_empty_university"
        return outcome
    if mapped is None:
        outcome.outcome = "skipped_unmapped_university"
        return outcome
    if mapped.skipped:
        outcome.outcome = "skipped_university_marked_skip"
        return outcome

    master_university_id = mapped.master_university_id
    flags: list[str] = []
    try:
        fields = await build_fields(row, flags, client, fx_cache)
    except RowSkipped as exc:
        outcome.outcome = f"skipped_{exc.reason}"
        outcome.flags = flags
        return outcome
    except ValidationError as exc:
        outcome.outcome = "skipped_invalid"
        outcome.error = str(exc)
        outcome.flags = flags
        return outcome
    except (ValueError, httpx.HTTPError) as exc:
        outcome.outcome = "skipped_fx_error"
        outcome.error = str(exc)
        outcome.flags = flags
        return outcome

    outcome.flags = flags
    if master_university_id not in existing_entries_cache:
        entries = await list_course_entries(engine, master_university_id)
        existing_entries_cache[master_university_id] = _EntryIndex(entries)
    existing = existing_entries_cache[master_university_id]
    seen = seen_identity_cache.setdefault(master_university_id, set())
    key = dedup_key(fields.course_details.course_name, fields.course_details.degree_level)
    identity: object = crm_course_id if crm_course_id is not None else key

    if crm_course_id is not None:
        # Feeds sync_crm_seen's removal-detection after the whole commit
        # finishes -- recorded regardless of this row's own outcome below
        # (imported/updated/unchanged/duplicate), since "CRM told us about
        # this course in this sync" is true the moment the id is parsed,
        # not only when something changed.
        seen_crm_ids_cache.setdefault(master_university_id, set()).add(crm_course_id)

    # A row matching an EARLIER row from this same run, regardless of what
    # that first occurrence did (imported/updated/unchanged) -- real,
    # common case: the source data itself repeats the same course/id
    # multiple times. Checked before the existing-course lookup so a
    # repeat never re-applies the same update N times for N identical rows.
    if identity in seen:
        outcome.outcome = "skipped_duplicate_in_csv"
        return outcome
    seen.add(identity)

    existing_entry = existing.find(crm_course_id, key)
    if existing_entry is not None:
        merged_fields, changed_fields = merge_course_fields(existing_entry.fields, fields)
        if not changed_fields:
            outcome.outcome = "unchanged"
            return outcome
        outcome.flags = flags + [f"updated_field:{name}" for name in changed_fields]
        if commit:
            updated = await update_course_entry(
                engine,
                master_university_id,
                existing_entry.id,
                merged_fields,
                crm_course_id,
                crm_university_id_int,
            )
            existing.put(updated, crm_course_id)
            outcome.outcome = "updated"
            outcome.entry_id = updated.id
        else:
            outcome.outcome = "would_update"
        return outcome

    if commit:
        created = await create_course_entry(
            engine,
            master_university_id,
            fields,
            source="crm",
            crm_course_id=crm_course_id,
            crm_university_id=crm_university_id_int,
        )
        existing.put(created, crm_course_id)
        outcome.outcome = "imported"
        outcome.entry_id = created.id
    else:
        outcome.outcome = "would_import"
    return outcome


_SAMPLE_LIMIT = 25


class ValidationReport(BaseModel):
    total_rows: int
    counts: dict[str, int]
    samples: dict[str, list[RowOutcome]]


async def _iter_dry_run_outcomes(
    engine: AsyncEngine, redis: Redis, session_id: str
) -> AsyncIterator[RowOutcome]:
    """Shared by validate_session (aggregate counts + a capped on-screen
    preview) and export_validation_csv (every row, uncapped, for an admin to
    audit in a spreadsheet) -- one real pass over the CSV, never duplicated
    logic between the two."""
    record = await _load_session_record(redis, session_id)
    rows = _load_rows(record["csv_path"])
    mapping = await get_mapping(engine)

    fx_cache: dict[str, float] = {}
    existing_entries_cache: dict[str, _EntryIndex] = {}
    seen_identity_cache: dict[str, set[object]] = {}
    seen_crm_ids_cache: dict[str, set[int]] = {}

    async with httpx.AsyncClient() as client:
        for row_index, row in enumerate(rows):
            yield await _process_row(
                row,
                row_index,
                mapping,
                engine,
                client,
                fx_cache,
                existing_entries_cache,
                seen_identity_cache,
                seen_crm_ids_cache,
                commit=False,
            )


async def validate_session(engine: AsyncEngine, redis: Redis, session_id: str) -> ValidationReport:
    counts: Counter[str] = Counter()
    samples: dict[str, list[RowOutcome]] = {}
    total_rows = 0

    async for outcome in _iter_dry_run_outcomes(engine, redis, session_id):
        total_rows += 1
        counts[outcome.outcome] += 1
        bucket = samples.setdefault(outcome.outcome, [])
        if len(bucket) < _SAMPLE_LIMIT:
            bucket.append(outcome)

    return ValidationReport(total_rows=total_rows, counts=dict(counts), samples=samples)


def _csv_escape(value: str) -> str:
    if any(c in value for c in (",", '"', "\n")):
        return '"' + value.replace('"', '""') + '"'
    return value


async def export_validation_csv(engine: AsyncEngine, redis: Redis, session_id: str) -> bytes:
    """Every row's outcome, uncapped -- validate_session's on-screen preview
    caps each outcome at _SAMPLE_LIMIT samples, too few to actually audit
    hundreds of flagged rows. This is for opening in a spreadsheet and
    checking the real thing: e.g. filtering to skipped_duplicate_in_csv and
    confirming each row really does repeat an earlier one."""
    lines = ["row_index,university,course_name,outcome,flags,error"]
    async for outcome in _iter_dry_run_outcomes(engine, redis, session_id):
        lines.append(
            ",".join(
                _csv_escape(v)
                for v in (
                    str(outcome.row_index),
                    outcome.university,
                    outcome.course_name,
                    outcome.outcome,
                    "; ".join(outcome.flags),
                    outcome.error or "",
                )
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


class CommitStatus(BaseModel):
    status: Literal["not_started", "processing", "done", "failed"] = "not_started"
    processed: int = 0
    total: int = 0
    counts: dict[str, int] = Field(default_factory=dict)
    error: str | None = None


async def get_commit_status(redis: Redis, session_id: str) -> CommitStatus:
    raw = await redis.get(_commit_key(session_id))
    if raw is None:
        return CommitStatus()
    return CommitStatus(**json.loads(raw))


async def _set_commit_status(redis: Redis, session_id: str, status: CommitStatus) -> None:
    await redis.set(_commit_key(session_id), status.model_dump_json(), ex=SESSION_TTL_SECONDS)


_PROGRESS_UPDATE_EVERY = 50


async def commit_session(
    engine: AsyncEngine, settings: Settings, redis: Redis, session_id: str
) -> None:
    """Meant to be scheduled as a FastAPI BackgroundTask -- a real run is
    tens of thousands of sequential awaited DB calls, too slow to hold an
    HTTP request open for. Idempotent across retries: a row's outcome
    (insert/update/no-op) is decided from a real DB read at the start of
    the run, so re-running this for the same session after a crash/restart
    just re-reports already-applied rows as skipped_duplicate_in_db/
    unchanged rather than double-inserting or re-updating.

    The caller (app/api/routes/course_entry_import.py) already acquired
    course_import_lock for this session_id before scheduling this as a
    background task -- released here, unconditionally, on every exit path
    (success, a caught failure, or an unexpected exception), so the lock
    can never outlive the run that holds it."""
    try:
        await _commit_session_impl(engine, settings, redis, session_id)
    finally:
        await course_import_lock.release(redis, session_id)


async def _auto_upload_touched_universities_for_scrape(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_ids: set[str]
) -> int:
    """After a commit, push every course entry edited since it was last
    pushed (course_entries.list_entries_needing_scrape_push -- real
    DB-state, not just what this run happened to touch, so it also catches
    up on anything a human edited but never pushed) for each university
    this run actually saw data for. Real request (2026-10): new/updated
    courses should be ready for the data team to scrape/review the moment
    a CRM sync finishes, without a separate manual push step per course.

    One course entry's push failing (a bad PDF render, a transient PDF-
    storage error) is logged and skipped, never aborting the rest -- the
    commit's own real work is already fully done by the time this runs."""
    pushed = 0
    for master_university_id in master_university_ids:
        entries = await list_entries_needing_scrape_push(engine, master_university_id)
        for entry in entries:
            try:
                await course_entry_scrape_push.push_entry_to_scrape(
                    engine, settings, redis, master_university_id, entry.id
                )
                pushed += 1
            except Exception:  # noqa: BLE001 -- one course's push failure must never block the rest
                logger.warning(
                    "auto-upload-for-scrape failed for course entry %s (university %s)",
                    entry.id,
                    master_university_id,
                    exc_info=True,
                )
    return pushed


async def _commit_session_impl(
    engine: AsyncEngine, settings: Settings, redis: Redis, session_id: str
) -> None:
    try:
        record = await _load_session_record(redis, session_id)
    except SessionNotFoundError as exc:
        await _set_commit_status(redis, session_id, CommitStatus(status="failed", error=str(exc)))
        return

    rows = _load_rows(record["csv_path"])
    mapping = await get_mapping(engine)
    total = len(rows)
    counts: Counter[str] = Counter()
    fx_cache: dict[str, float] = {}
    existing_entries_cache: dict[str, _EntryIndex] = {}
    seen_identity_cache: dict[str, set[object]] = {}
    seen_crm_ids_cache: dict[str, set[int]] = {}

    await _set_commit_status(
        redis, session_id, CommitStatus(status="processing", processed=0, total=total)
    )

    try:
        async with httpx.AsyncClient() as client:
            for row_index, row in enumerate(rows):
                outcome = await _process_row(
                    row,
                    row_index,
                    mapping,
                    engine,
                    client,
                    fx_cache,
                    existing_entries_cache,
                    seen_identity_cache,
                    seen_crm_ids_cache,
                    commit=True,
                )
                counts[outcome.outcome] += 1
                processed = row_index + 1
                if processed % _PROGRESS_UPDATE_EVERY == 0 or processed == total:
                    await _set_commit_status(
                        redis,
                        session_id,
                        CommitStatus(
                            status="processing",
                            processed=processed,
                            total=total,
                            counts=dict(counts),
                        ),
                    )

        # Removal detection (course_entries.sync_crm_seen) -- ONLY for a
        # university this run actually saw at least one row for
        # (seen_crm_ids_cache's own keys), never the full mapping table.
        #
        # Real incident, 2026-09-27: the original version here iterated
        # EVERY currently-mapped university and defaulted to an empty
        # seen-set for any not touched by this particular run, on the
        # theory that fetch_crm_courses always pages to the CRM's real
        # `total`, so "zero rows this run" was assumed to mean "CRM
        # genuinely has nothing for it now." That assumption only holds
        # if the row set commit_session is working from is guaranteed to
        # be a fresh, complete, just-fetched catalog -- but a session's
        # CSV is a static snapshot (sessions persist up to
        # SESSION_TTL_SECONDS and can legitimately be re-validated/
        # re-committed later, e.g. after finishing more mapping
        # decisions), and a mapping can gain a NEW currently-mapped
        # university after an older session was already created. Real
        # damage this caused: 5,827 genuinely-still-real courses across 5
        # universities got marked pending_removal in one run, because
        # each was a university the run's own session didn't happen to
        # include -- not because CRM had actually removed them.
        #
        # Trade-off of the fix: a university whose CRM courses are ALL
        # truly gone now only gets flagged once a run's row set actually
        # represents it (which a fresh full sync always will, for every
        # university with real current CRM data) -- worst case, a
        # genuinely fully-vacated university's stale courses linger
        # un-flagged a little longer, which is a far smaller, easily
        # manually-corrected harm than mass-flagging real, current data.
        for master_university_id, seen_crm_ids in seen_crm_ids_cache.items():
            await sync_crm_seen(engine, master_university_id, seen_crm_ids)

        await _auto_upload_touched_universities_for_scrape(
            engine, settings, redis, set(seen_crm_ids_cache)
        )
    except Exception as exc:  # noqa: BLE001 -- last-resort: never leave "processing" stuck forever
        await _set_commit_status(
            redis,
            session_id,
            CommitStatus(
                status="failed",
                processed=sum(counts.values()),
                total=total,
                counts=dict(counts),
                error=repr(exc),
            ),
        )
        return

    await _set_commit_status(
        redis,
        session_id,
        CommitStatus(status="done", processed=total, total=total, counts=dict(counts)),
    )
