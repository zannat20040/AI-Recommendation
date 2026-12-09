"""Sitemap discovery persistence (docs/adr-intake-based-courses.md, Flow step 1).

Runs sitemap_discovery (collect -> prefilter -> AI classify URL list only) and
stores the result in `discovered_url`, diffing against what was seen before:

  new      first time this URL is seen            -> state 'new' (admin decides)
  changed  lastmod differs from the stored one    -> reported, state kept
  gone     previously seen, no longer in sitemap  -> state 'gone' (flagged, never deleted)

Accepting a `course_detail` URL makes it eligible for an "ingest" run (initial
course creation). Nothing here fetches page content or touches the catalog.
"""

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import sitemap_discovery as sd
from app.services.llm import StructuredLLM
from app.services.sitemap_discovery import BytesFetcher

DISCOVERY_STATES = ("new", "accepted", "ignored", "gone")


class NoBaseUrlError(Exception):
    def __init__(self, university_id: str) -> None:
        super().__init__(
            f"no website known for {university_id!r}: pass base_url or add a whitelist link first"
        )


class DiscoveredUrl(BaseModel):
    id: int
    url: str
    category: str
    course_name_hint: str | None
    lastmod: str | None
    state: str
    last_ingested_at: str | None = None


class DiscoveryReport(BaseModel):
    base_url: str
    sitemap_found: bool
    sitemaps_fetched: int
    truncated: bool
    candidates: int
    new: int = 0
    changed: int = 0
    gone: int = 0
    unchanged: int = 0
    by_category: dict[str, int] = Field(default_factory=dict)


class DiscoveredUrlPage(BaseModel):
    items: list[DiscoveredUrl]
    total: int
    limit: int
    offset: int


_SELECT_WEBSITE = text(
    "SELECT official_website FROM university_metadata WHERE master_university_id = :uid"
)
_SET_WEBSITE = text(
    "UPDATE university_metadata SET official_website = :url WHERE master_university_id = :uid"
)
_SELECT_BASE = text(
    "SELECT url FROM university_whitelist_urls "
    "WHERE master_university_id = :uid AND status = 'active' ORDER BY id LIMIT 1"
)
_SELECT_EXISTING = text(
    "SELECT normalized_url, lastmod, state FROM discovered_url WHERE master_university_id = :uid"
)
_UPSERT = text("""
    INSERT INTO discovered_url
        (master_university_id, url, normalized_url, category, course_name_hint, lastmod)
    VALUES (:uid, :url, :norm, :category, :hint, :lastmod)
    ON CONFLICT (master_university_id, normalized_url) DO UPDATE SET
        url = EXCLUDED.url,
        category = EXCLUDED.category,
        course_name_hint = EXCLUDED.course_name_hint,
        lastmod = EXCLUDED.lastmod,
        last_seen_at = CURRENT_TIMESTAMP,
        state = CASE WHEN discovered_url.state = 'gone' THEN 'new' ELSE discovered_url.state END
""")
_MARK_GONE = text("""
    UPDATE discovered_url SET state = 'gone'
    WHERE master_university_id = :uid AND normalized_url = ANY(:norms) AND state != 'gone'
""")
_SET_STATE = text("""
    UPDATE discovered_url SET state = :state
    WHERE master_university_id = :uid AND id = ANY(:ids) AND state != 'gone'
""")


async def resolve_base_url(engine: AsyncEngine, university_id: str, base_url: str | None) -> str:
    if base_url and base_url.strip():
        return base_url.strip()
    async with engine.connect() as conn:
        found = (await conn.execute(_SELECT_WEBSITE, {"uid": university_id})).scalar()
        if not found:  # universities set up before the official-website field existed
            found = (await conn.execute(_SELECT_BASE, {"uid": university_id})).scalar()
    if not found:
        raise NoBaseUrlError(university_id)
    return str(found)


async def get_official_website(engine: AsyncEngine, university_id: str) -> str | None:
    async with engine.connect() as conn:
        value = (await conn.execute(_SELECT_WEBSITE, {"uid": university_id})).scalar()
    return str(value) if value else None


async def set_official_website(engine: AsyncEngine, university_id: str, url: str | None) -> None:
    async with engine.begin() as conn:
        await conn.execute(_SET_WEBSITE, {"uid": university_id, "url": url})


async def discover(
    engine: AsyncEngine,
    fetcher: BytesFetcher,
    llm: StructuredLLM,
    university_id: str,
    base_url: str,
) -> DiscoveryReport:
    """LLMRateLimitError propagates (nothing is persisted until classification
    succeeded, so a quota failure leaves the previous discovery intact)."""
    collection = await sd.collect_sitemap_urls(fetcher, base_url)
    candidates = sd.prefilter_urls(collection.urls, base_url)
    report = DiscoveryReport(
        base_url=base_url,
        sitemap_found=collection.found_sitemap,
        sitemaps_fetched=collection.sitemaps_fetched,
        truncated=collection.truncated,
        candidates=len(candidates),
    )
    if not collection.found_sitemap:
        return report
    classified = await sd.classify_urls(llm, candidates)

    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_EXISTING, {"uid": university_id})).all()
    existing = {r[0]: (r[1], r[2]) for r in rows}

    seen: set[str] = set()
    params: list[dict[str, Any]] = []
    for item in classified:
        norm = sd.normalize_candidate(item.url)
        seen.add(norm)
        if norm not in existing:
            report.new += 1
        elif existing[norm][0] != item.lastmod and item.lastmod is not None:
            report.changed += 1
        else:
            report.unchanged += 1
        report.by_category[item.category] = report.by_category.get(item.category, 0) + 1
        params.append(
            {
                "uid": university_id,
                "url": item.url,
                "norm": norm,
                "category": item.category,
                "hint": item.course_name_hint,
                "lastmod": item.lastmod,
            }
        )
    # Only mark gone when the sitemap was read completely: a truncated read
    # would wrongly declare every unread URL gone.
    gone = (
        []
        if collection.truncated
        else [n for n, (_, state) in existing.items() if n not in seen and state != "gone"]
    )
    report.gone = len(gone)
    async with engine.begin() as conn:
        if params:
            await conn.execute(_UPSERT, params)
        if gone:
            await conn.execute(_MARK_GONE, {"uid": university_id, "norms": gone})
    return report


async def list_discovered(
    engine: AsyncEngine,
    university_id: str,
    *,
    state: str | None = None,
    category: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> DiscoveredUrlPage:
    where = "master_university_id = :uid"
    params: dict[str, Any] = {"uid": university_id, "limit": limit, "offset": offset}
    if state:
        where += " AND state = :state"
        params["state"] = state
    if category:
        where += " AND category = :category"
        params["category"] = category
    async with engine.connect() as conn:
        total = (
            await conn.execute(text(f"SELECT count(*) FROM discovered_url WHERE {where}"), params)
        ).scalar_one()
        rows = (
            await conn.execute(
                text(
                    "SELECT id, url, category, course_name_hint, lastmod, state, last_ingested_at "
                    f"FROM discovered_url WHERE {where} ORDER BY category, url "
                    "LIMIT :limit OFFSET :offset"
                ),
                params,
            )
        ).all()
    items = [
        DiscoveredUrl(
            id=r[0],
            url=r[1],
            category=r[2],
            course_name_hint=r[3],
            lastmod=r[4],
            state=r[5],
            last_ingested_at=r[6].isoformat() if r[6] else None,
        )
        for r in rows
    ]
    return DiscoveredUrlPage(items=items, total=int(total), limit=limit, offset=offset)


async def set_state(engine: AsyncEngine, university_id: str, ids: list[int], state: str) -> int:
    """accept / ignore. 'gone' rows are never changed by an admin."""
    if state not in ("accepted", "ignored", "new"):
        raise ValueError(f"cannot set state {state!r}")
    async with engine.begin() as conn:
        result = await conn.execute(_SET_STATE, {"uid": university_id, "ids": ids, "state": state})
    return int(result.rowcount or 0)
