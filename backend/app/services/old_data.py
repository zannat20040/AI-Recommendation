"""Delete a university's data from before the intake-based course system, keeping
the university and everything its course intakes produced.

"Old" is every chunk, uploaded PDF, whitelist link and Course Entry that does not
belong to a course intake. A chunk belongs to an intake when its PDF is that
intake's pushed PDF. Pinecone first, then Postgres, like every other delete.
"""

from urllib.parse import urlsplit

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.config import Settings
from app.services import admin_actions, course_entries, search_cache, universities

REQUIREMENT_COLUMNS = (
    "min_ielts_required",
    "min_pte_required",
    "min_ielts_equivalent_required",
    "min_cgpa_required",
    "moi_allowed",
    "ielts_equivalent_allowed",
    "average_tuition_fee_annual_gbp",
    "average_living_cost_annual_gbp",
    "scholarship_available",
    "max_study_gap_years",
    "available_intakes",
    "available_degrees",
)

_INTAKE_PDF_IDS = """
    SELECT ci.pushed_pdf_source_id FROM course_intake ci
    JOIN course c ON c.id = ci.course_id
    WHERE c.master_university_id = :uid AND ci.pushed_pdf_source_id IS NOT NULL
"""

_SELECT_OLD_CHUNKS = text(f"""
    SELECT chunk_id, pinecone_status, status FROM university_chunks
    WHERE master_university_id = :uid
      AND (pdf_id IS NULL OR pdf_id NOT IN ({_INTAKE_PDF_IDS}))
    ORDER BY chunk_id
    """)

_COUNT_NEW_CHUNKS = text(f"""
    SELECT COUNT(*) FILTER (WHERE status = 'scraped') AS live,
           COUNT(*) FILTER (WHERE status = 'staging' AND superseded_at IS NULL) AS staged
    FROM university_chunks
    WHERE master_university_id = :uid AND pdf_id IN ({_INTAKE_PDF_IDS})
    """)

_OLD_PDFS_WHERE = f"""
    FROM university_pdf_sources
    WHERE master_university_id = :uid AND pdf_id NOT IN ({_INTAKE_PDF_IDS})
"""
_COUNT_OLD_PDFS = text(f"SELECT COUNT(*) {_OLD_PDFS_WHERE}")
_DELETE_OLD_PDFS = text(f"DELETE {_OLD_PDFS_WHERE}")

_COUNT_LINKS = text(
    "SELECT COUNT(*) FROM university_whitelist_urls WHERE master_university_id = :uid"
)
_DELETE_LINKS = text("DELETE FROM university_whitelist_urls WHERE master_university_id = :uid")

_COUNT_ENTRIES = text(
    "SELECT COUNT(*) FROM university_pdf_course_entries WHERE master_university_id = :uid"
)
_DELETE_ENTRIES = text(
    "DELETE FROM university_pdf_course_entries WHERE master_university_id = :uid"
)

_COUNT_REQUIREMENTS = text(
    f"SELECT num_nonnulls({', '.join(REQUIREMENT_COLUMNS)}) "
    "FROM university_metadata WHERE master_university_id = :uid"
)
_CLEAR_REQUIREMENTS = text(
    f"UPDATE university_metadata SET {', '.join(f'{c} = NULL' for c in REQUIREMENT_COLUMNS)}, "
    "last_updated = CURRENT_TIMESTAMP WHERE master_university_id = :uid"
)

# course-page discovery falls back to the first whitelist link when no official
# website is saved, so keep that site before the links go
_SELECT_WEBSITE_AND_LINK = text("""
    SELECT um.official_website,
           (SELECT url FROM university_whitelist_urls w
            WHERE w.master_university_id = um.master_university_id AND w.status = 'active'
            ORDER BY id LIMIT 1) AS first_link
    FROM university_metadata um WHERE um.master_university_id = :uid
    """)
_SET_WEBSITE = text(
    "UPDATE university_metadata SET official_website = :url WHERE master_university_id = :uid"
)


class OldDataPreview(BaseModel):
    links: int
    pdfs: int
    live_chunks: int
    other_chunks: int
    course_entries: int
    requirement_values: int
    new_live_chunks: int
    new_staged_chunks: int


class OldDataReport(BaseModel):
    master_university_id: str
    vectors_deleted: int = 0
    chunks_deleted: int = 0
    pdfs_deleted: int = 0
    urls_deleted: int = 0
    course_entries_deleted: int = 0
    requirements_cleared: bool = False
    success: bool
    error: str | None = None


async def preview(engine: AsyncEngine, university_id: str) -> OldDataPreview:
    if not await universities.university_exists(engine, university_id):
        raise universities.UniversityNotFoundError(university_id)
    params = {"uid": university_id}
    async with engine.connect() as conn:
        chunks = (await conn.execute(_SELECT_OLD_CHUNKS, params)).all()
        new = (await conn.execute(_COUNT_NEW_CHUNKS, params)).one()
        live = sum(1 for row in chunks if row.status == "scraped")
        return OldDataPreview(
            links=(await conn.execute(_COUNT_LINKS, params)).scalar_one(),
            pdfs=(await conn.execute(_COUNT_OLD_PDFS, params)).scalar_one(),
            live_chunks=live,
            other_chunks=len(chunks) - live,
            course_entries=(await conn.execute(_COUNT_ENTRIES, params)).scalar_one(),
            requirement_values=(await conn.execute(_COUNT_REQUIREMENTS, params)).scalar_one(),
            new_live_chunks=new.live,
            new_staged_chunks=new.staged,
        )


async def _keep_website(conn: AsyncConnection, university_id: str) -> None:
    row = (await conn.execute(_SELECT_WEBSITE_AND_LINK, {"uid": university_id})).one()
    if row.official_website or not row.first_link:
        return
    parts = urlsplit(row.first_link)
    if parts.scheme and parts.netloc:
        await conn.execute(
            _SET_WEBSITE, {"uid": university_id, "url": f"{parts.scheme}://{parts.netloc}/"}
        )


async def delete_old_data(
    engine: AsyncEngine,
    settings: Settings,
    redis: Redis,
    university_id: str,
    include_requirements: bool,
) -> OldDataReport:
    if not await universities.university_exists(engine, university_id):
        raise universities.UniversityNotFoundError(university_id)
    params = {"uid": university_id}
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_OLD_CHUNKS, params)).all()
    all_ids = [row.chunk_id for row in rows]
    synced_ids = [row.chunk_id for row in rows if row.pinecone_status == "synced"]

    await admin_actions._delete_synced_vectors(settings, synced_ids)  # Pinecone first

    try:
        async with engine.begin() as conn:
            chunks = 0
            if all_ids:
                result = await conn.execute(admin_actions._DELETE_CHUNKS, {"chunk_ids": all_ids})
                chunks = result.rowcount
            await _keep_website(conn, university_id)
            entries = (await conn.execute(_DELETE_ENTRIES, params)).rowcount
            pdfs = (await conn.execute(_DELETE_OLD_PDFS, params)).rowcount
            urls = (await conn.execute(_DELETE_LINKS, params)).rowcount
            if include_requirements:
                await conn.execute(_CLEAR_REQUIREMENTS, params)
            await course_entries._recompute_course_pdf_status(conn, university_id)
    except Exception as exc:
        _, orphan_error = await admin_actions._mark_orphaned_best_effort(engine, synced_ids)
        detail = f"; marking rows orphaned also failed ({orphan_error})" if orphan_error else ""
        return OldDataReport(
            master_university_id=university_id,
            vectors_deleted=len(synced_ids),
            success=False,
            error=(
                f"Postgres delete failed after {len(synced_ids)} vectors were removed: {exc} — "
                f"the affected chunks are marked orphaned; run this again to finish{detail}"
            ),
        )

    await search_cache.invalidate_university(redis, university_id)
    return OldDataReport(
        master_university_id=university_id,
        vectors_deleted=len(synced_ids),
        chunks_deleted=chunks,
        pdfs_deleted=pdfs,
        urls_deleted=urls,
        course_entries_deleted=entries,
        requirements_cleared=include_requirements,
        success=True,
    )
