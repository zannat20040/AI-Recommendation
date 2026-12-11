"""Read model for the admin UI's universities list.

Pure reads — no writes, no Pinecone calls. Chunk counts follow the status
vocabulary (staging | scraped | flagged) plus the two bookkeeping views the
admin needs: superseded (retired staging awaiting Purge) and orphaned
(rows whose Pinecone vector is missing).

Per-university detail lives in university_detail.py, which imports
ChunkCounts/_chunk_counts/_CHUNK_COUNTS_SELECT from here since the detail
page's chunk counts use the identical column set as the list's, just scoped
to one university instead of grouped by university.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class ChunkCounts(BaseModel):
    staging: int = 0  # pending promotion (not superseded)
    scraped: int = 0  # live
    flagged: int = 0  # retired, awaiting Purge
    superseded: int = 0  # staging that will never go live, awaiting Purge
    orphaned: int = 0  # rows with no Pinecone vector, ANY status (general
    # bookkeeping visibility -- not the Retry Sync action's own scope, see below)
    purge_failed: int = 0  # stamped purge_failed_at — a Purge's Pinecone delete
    # failed and needs a retry; never silent, always visible on the university
    retryable_orphaned: int = 0  # pinecone_status='orphaned' AND (status='scraped'
    # OR (status='staging' AND superseded_at IS NULL)) -- the Retry Sync
    # action's exact eligibility scope (app.services.retry_sync.
    # retry_chunk_sync). Deliberately narrower than `orphaned` above:
    # flagged chunks, and staging chunks already superseded, have a working
    # remedy instead (Purge, since they're retired content either way).
    # staging-and-not-superseded is included here (2026-10, real production
    # incident) specifically BECAUSE it's what blocks cutover's own
    # completeness check for the whole batch, and Purge never touches it.


class UniversitySummary(BaseModel):
    master_university_id: str
    university_name: str
    country: str | None = None
    last_updated: datetime
    active_urls: int = 0
    removed_urls: int = 0
    urls_with_errors: int = 0
    active_pdfs: int = 0
    chunks: ChunkCounts = ChunkCounts()
    pending_field_count: int = 0  # fields awaiting explicit review (not just "any unapplied row")
    delta_check_failed: bool = False
    intake_count: int = 0  # DIFFERENT active intake periods (Fall 2027, Winter 2027...), not rows
    course_count: int = 0  # courses (intake-based system) for this university
    pages_needing_paste: int = 0  # pages of the latest course run waiting for pasted text
    courses_pending_scrape: int = 0  # course entries edited since their last push
    # to scrape (course_entries.list_entries_needing_scrape_push's own WHERE
    # clause) -- new/updated-via-CRM-sync courses land here automatically
    # (course_entry_import.py auto-uploads them), so the data team can see,
    # per university, what's ready to review and scrape.


_SELECT_ALL_UNIVERSITIES = text("""
    SELECT master_university_id, university_name, country, last_updated
    FROM university_metadata
    ORDER BY university_name
    """)

_URL_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id,
           COUNT(*) FILTER (WHERE status = 'active') AS active_urls,
           COUNT(*) FILTER (WHERE status = 'removed') AS removed_urls,
           COUNT(*) FILTER (WHERE status = 'active' AND last_scrape_error IS NOT NULL)
               AS urls_with_errors
    FROM university_whitelist_urls
    GROUP BY master_university_id
    """)

_PDF_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id,
           COUNT(*) FILTER (WHERE status = 'active') AS active_pdfs
    FROM university_pdf_sources
    GROUP BY master_university_id
    """)

_COURSE_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id, COUNT(*) AS n FROM course GROUP BY master_university_id
    """)

_INTAKE_COUNTS_BY_UNIVERSITY = text("""
    SELECT c.master_university_id,
           COUNT(DISTINCT (ci.intake_year, ci.intake_month, ci.intake_term)) AS n
    FROM course_intake ci JOIN course c ON c.id = ci.course_id
    WHERE ci.status = 'active'
    GROUP BY c.master_university_id
    """)

# only the newest run of each university: older runs' leftovers are history
_NEEDS_PASTE_BY_UNIVERSITY = text("""
    SELECT r.master_university_id, COUNT(*) AS n
    FROM refresh_run_item i
    JOIN refresh_run r ON r.id = i.run_id
    WHERE i.state = 'needs_paste'
      AND r.id = (SELECT MAX(id) FROM refresh_run x
                  WHERE x.master_university_id = r.master_university_id)
    GROUP BY r.master_university_id
    """)

_CHUNK_COUNTS_SELECT = """
    COUNT(*) FILTER (WHERE status = 'staging' AND superseded_at IS NULL) AS staging,
    COUNT(*) FILTER (WHERE status = 'scraped') AS scraped,
    COUNT(*) FILTER (WHERE status = 'flagged') AS flagged,
    COUNT(*) FILTER (WHERE status = 'staging' AND superseded_at IS NOT NULL) AS superseded,
    COUNT(*) FILTER (WHERE pinecone_status = 'orphaned') AS orphaned,
    COUNT(*) FILTER (WHERE purge_failed_at IS NOT NULL) AS purge_failed,
    COUNT(*) FILTER (WHERE status = 'scraped' AND pinecone_status = 'orphaned')
        AS retryable_orphaned
    """

_CHUNK_COUNTS_BY_UNIVERSITY = text(f"""
    SELECT master_university_id, {_CHUNK_COUNTS_SELECT}
    FROM university_chunks
    GROUP BY master_university_id
    """)

_PENDING_FIELD_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id, COUNT(*) AS pending_count
    FROM university_metadata_staging
    WHERE field_name IS NOT NULL AND applied_at IS NULL AND superseded_at IS NULL
    GROUP BY master_university_id
    """)

# Same WHERE clause as course_entries.list_entries_needing_scrape_push's own
# per-university query, just grouped across every university in one pass
# instead of queried one at a time.
_PENDING_SCRAPE_COUNTS_BY_UNIVERSITY = text("""
    SELECT master_university_id, COUNT(*) AS pending_count
    FROM university_pdf_course_entries
    WHERE pushed_at IS NULL OR updated_at > pushed_at
    GROUP BY master_university_id
    """)

# The absolute newest row overall (any field, or the field_name-IS-NULL
# marker for a run that failed before extracting anything) tells us whether
# the MOST RECENT delta-check attempt is currently a failure. Once a later
# successful run's field rows exist, this naturally reads as "not failed"
# again -- the newest row is one of those, whose error is always NULL.
_LATEST_STAGING_ROW_BY_UNIVERSITY = text("""
    SELECT DISTINCT ON (master_university_id) master_university_id, error
    FROM university_metadata_staging
    ORDER BY master_university_id, id DESC
    """)


def _chunk_counts(row: Any) -> ChunkCounts:
    return ChunkCounts(
        staging=row.staging,
        scraped=row.scraped,
        flagged=row.flagged,
        superseded=row.superseded,
        orphaned=row.orphaned,
        purge_failed=row.purge_failed,
        retryable_orphaned=row.retryable_orphaned,
    )


async def list_universities(engine: AsyncEngine) -> list[UniversitySummary]:
    async with engine.connect() as conn:
        universities_rows = (await conn.execute(_SELECT_ALL_UNIVERSITIES)).all()
        url_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_URL_COUNTS_BY_UNIVERSITY)).all()
        }
        pdf_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_PDF_COUNTS_BY_UNIVERSITY)).all()
        }
        chunk_counts = {
            row.master_university_id: row
            for row in (await conn.execute(_CHUNK_COUNTS_BY_UNIVERSITY)).all()
        }
        pending_counts = {
            row.master_university_id: row.pending_count
            for row in (await conn.execute(_PENDING_FIELD_COUNTS_BY_UNIVERSITY)).all()
        }
        pending_scrape_counts = {
            row.master_university_id: row.pending_count
            for row in (await conn.execute(_PENDING_SCRAPE_COUNTS_BY_UNIVERSITY)).all()
        }
        course_counts = {
            row.master_university_id: row.n
            for row in (await conn.execute(_COURSE_COUNTS_BY_UNIVERSITY)).all()
        }
        intake_counts = {
            row.master_university_id: row.n
            for row in (await conn.execute(_INTAKE_COUNTS_BY_UNIVERSITY)).all()
        }
        paste_counts = {
            row.master_university_id: row.n
            for row in (await conn.execute(_NEEDS_PASTE_BY_UNIVERSITY)).all()
        }
        latest_rows = {
            row.master_university_id: row
            for row in (await conn.execute(_LATEST_STAGING_ROW_BY_UNIVERSITY)).all()
        }

    summaries = []
    for row in universities_rows:
        university_id = row.master_university_id
        urls = url_counts.get(university_id)
        pdfs = pdf_counts.get(university_id)
        chunks = chunk_counts.get(university_id)
        latest = latest_rows.get(university_id)
        summaries.append(
            UniversitySummary(
                master_university_id=university_id,
                university_name=row.university_name,
                country=row.country,
                last_updated=row.last_updated,
                active_urls=urls.active_urls if urls else 0,
                removed_urls=urls.removed_urls if urls else 0,
                urls_with_errors=urls.urls_with_errors if urls else 0,
                active_pdfs=pdfs.active_pdfs if pdfs else 0,
                chunks=_chunk_counts(chunks) if chunks else ChunkCounts(),
                pending_field_count=pending_counts.get(university_id, 0),
                delta_check_failed=latest is not None and latest.error is not None,
                intake_count=intake_counts.get(university_id, 0),
                course_count=course_counts.get(university_id, 0),
                pages_needing_paste=paste_counts.get(university_id, 0),
                courses_pending_scrape=pending_scrape_counts.get(university_id, 0),
            )
        )
    return summaries


UniversitySort = Literal[
    "name",
    "country",
    "live",
    "flagged",
    "no_content",
    "staged",
    "needs_paste",
    "missing_vectors",
]


class UniversityListPage(BaseModel):
    """One server-side page of the universities list, plus the numbers the
    page used to derive in the browser from the full list."""

    items: list[UniversitySummary]
    page: int
    page_size: int
    total: int  # rows matching the active search/filters (what is being paged)
    total_pages: int
    total_universities: int  # every university, ignoring search/filters
    needs_sync_retry_count: int  # universities with a retryable orphaned chunk (all)
    countries: list[str]  # one real country per case-insensitive spelling, for the dropdown


def page_universities(
    summaries: list[UniversitySummary],
    *,
    page: int,
    page_size: int,
    search: str | None,
    country: str | None,
    only_needs_sync_retry: bool,
    sort: UniversitySort,
) -> UniversityListPage:
    """Filter, sort and slice an already-built list -- the exact rules the
    admin page used to apply in the browser. "no_content", "staged",
    "needs_paste" and "missing_vectors" are real filters (they hide everything that doesn't
    match); the other sort values only reorder. Pure and DB-free so every rule
    is unit-testable. A page past the end is clamped to the last real page."""
    query = (search or "").strip().lower()
    wanted_country = (country or "").lower()

    def keep(u: UniversitySummary) -> bool:
        if (
            query
            and query not in u.university_name.lower()
            and query not in (u.master_university_id.lower())
        ):
            return False
        if wanted_country and (u.country or "").lower() != wanted_country:
            return False
        if only_needs_sync_retry and u.chunks.retryable_orphaned <= 0:
            return False
        if sort == "no_content" and not (u.chunks.scraped == 0 and u.chunks.staging == 0):
            return False
        if sort == "staged" and u.chunks.staging <= 0:
            return False
        if sort == "needs_paste" and u.pages_needing_paste <= 0:
            return False
        if sort == "missing_vectors" and u.chunks.orphaned <= 0:
            return False
        return True

    # name order first (id as a unique tiebreak) so every other sort inherits a
    # stable, repeatable order for equal keys -- pages never repeat or skip rows
    ordered = sorted(
        summaries, key=lambda u: (u.university_name.casefold(), u.master_university_id)
    )
    matching = [u for u in ordered if keep(u)]
    if sort == "country":
        matching.sort(key=lambda u: (u.country or "").casefold())
    elif sort == "live":
        matching.sort(key=lambda u: -u.chunks.scraped)
    elif sort == "flagged":
        matching.sort(key=lambda u: -u.chunks.flagged)
    elif sort == "staged":
        matching.sort(key=lambda u: -u.chunks.staging)
    elif sort == "needs_paste":
        matching.sort(key=lambda u: -u.pages_needing_paste)
    elif sort == "missing_vectors":
        matching.sort(key=lambda u: -u.chunks.orphaned)

    total = len(matching)
    total_pages = max(1, -(-total // page_size))
    page = min(page, total_pages)
    start = (page - 1) * page_size

    countries: dict[str, str] = {}
    for u in ordered:
        if u.country:
            countries.setdefault(u.country.lower(), u.country)

    return UniversityListPage(
        items=matching[start : start + page_size],
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        total_universities=len(summaries),
        needs_sync_retry_count=sum(1 for u in summaries if u.chunks.retryable_orphaned > 0),
        countries=list(countries.values()),
    )


async def list_universities_page(
    engine: AsyncEngine,
    *,
    page: int,
    page_size: int,
    search: str | None,
    country: str | None,
    only_needs_sync_retry: bool,
    sort: UniversitySort,
) -> UniversityListPage:
    return page_universities(
        await list_universities(engine),
        page=page,
        page_size=page_size,
        search=search,
        country=country,
        only_needs_sync_retry=only_needs_sync_retry,
        sort=sort,
    )
