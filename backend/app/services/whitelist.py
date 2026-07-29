import asyncio

from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import cutover, search_cache, universities
from app.services.urls import normalize_url


class WhitelistCandidate(BaseModel):
    url: str
    normalized_url: str


class WhitelistPlan(BaseModel):
    to_add: list[WhitelistCandidate]
    skipped_existing: list[str]


class WhitelistEntry(BaseModel):
    id: int
    url: str
    normalized_url: str


class WhitelistResult(BaseModel):
    added: list[WhitelistEntry]
    skipped_existing: list[str]


class WhitelistUrlNotFoundError(Exception):
    def __init__(self, url_id: int) -> None:
        super().__init__(f"whitelist url {url_id} does not exist for this university")
        self.url_id = url_id


class RemoveCascadeError(Exception):
    """The live-chunk flag cascade could not be confirmed in Pinecone.

    The whole removal rolled back (URL still active, chunks untouched in
    Postgres) and the Pinecone flip was reverted best-effort — retrying the
    Remove action is safe.
    """


class WhitelistRemovedEntry(BaseModel):
    id: int
    url: str
    status: str
    chunks_superseded: int = 0  # still-staging chunks retired with the URL (never go live)
    chunks_flagged: int = 0  # live 'scraped' chunks flagged immediately (the flag cascade)


class WhitelistRestoredEntry(BaseModel):
    id: int
    url: str
    status: str  # back to 'active'; content returns after the next scrape + cutover


def plan_additions(urls: list[str], existing_normalized: set[str]) -> WhitelistPlan:
    """Decide which URLs are genuinely new.

    Two URLs whose normalized forms match are the same link — whether the
    duplicate is already in the database or earlier in the same request.
    """
    seen = set(existing_normalized)
    to_add: list[WhitelistCandidate] = []
    skipped: list[str] = []
    for url in urls:
        normalized = normalize_url(url)
        if normalized in seen:
            skipped.append(url)
        else:
            seen.add(normalized)
            to_add.append(WhitelistCandidate(url=url, normalized_url=normalized))
    return WhitelistPlan(to_add=to_add, skipped_existing=skipped)


_SELECT_NORMALIZED = text("""
    SELECT normalized_url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id
    """)

_SELECT_ACTIVE_ENTRIES = text("""
    SELECT id, url, normalized_url FROM university_whitelist_urls
    WHERE master_university_id = :master_university_id AND status = 'active'
    ORDER BY id
    """)

_INSERT_WHITELIST_URL = text("""
    INSERT INTO university_whitelist_urls (master_university_id, url, normalized_url)
    VALUES (:master_university_id, :url, :normalized_url)
    RETURNING id
    """)

# flag, never delete: removed rows stay for audit and can be re-activated (CLAUDE.md)
_FLAG_URL_REMOVED = text("""
    UPDATE university_whitelist_urls SET status = 'removed'
    WHERE id = :url_id AND master_university_id = :master_university_id
    RETURNING id, url, status
    """)

# removing a source retires its staged-but-not-live content in the SAME
# transaction: superseded chunks are excluded from cutover, so content from a
# removed URL can never be promoted (still no delete — Purge is separate)
_SUPERSEDE_URL_STAGING_CHUNKS = text("""
    UPDATE university_chunks SET superseded_at = CURRENT_TIMESTAMP
    WHERE master_university_id = :master_university_id
      AND source_type = 'url' AND source_url = :url
      AND status = 'staging' AND superseded_at IS NULL
    """)

# the flag cascade: a removed URL's LIVE chunks stop serving immediately —
# flagged in Postgres and in the Pinecone vector metadata (confirmed) before
# the transaction commits, same safety order as the cutover flip
_SELECT_LIVE_URL_CHUNKS_FOR_UPDATE = text("""
    SELECT chunk_id FROM university_chunks
    WHERE master_university_id = :master_university_id
      AND source_type = 'url' AND source_url = :url AND status = 'scraped'
    ORDER BY chunk_id
    FOR UPDATE
    """)

_FLAG_CHUNKS = text("""
    UPDATE university_chunks SET status = 'flagged'
    WHERE chunk_id = ANY(:chunk_ids)
    """)

# restore = un-flag, symmetric with remove's idempotent flag; the retry
# marker is cleared so the URL re-enters the next scrape run cleanly
_RESTORE_URL = text("""
    UPDATE university_whitelist_urls SET status = 'active', last_scrape_error = NULL
    WHERE id = :url_id AND master_university_id = :master_university_id
    RETURNING id, url, status
    """)


async def get_normalized_whitelist(engine: AsyncEngine, master_university_id: str) -> set[str]:
    async with engine.connect() as conn:
        result = await conn.execute(
            _SELECT_NORMALIZED, {"master_university_id": master_university_id}
        )
        return set(result.scalars())


async def get_active_whitelist_entries(
    engine: AsyncEngine, master_university_id: str
) -> list[WhitelistEntry]:
    """Active rows with their ids — the sync diff needs ids to offer Remove."""
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                _SELECT_ACTIVE_ENTRIES, {"master_university_id": master_university_id}
            )
        ).all()
    return [
        WhitelistEntry(id=row.id, url=row.url, normalized_url=row.normalized_url) for row in rows
    ]


async def flag_url_removed(
    engine: AsyncEngine, settings: Settings, redis: Redis, master_university_id: str, url_id: int
) -> WhitelistRemovedEntry:
    """Remove Link — the flag cascade, all in one transaction:

    - the whitelist row is flagged 'removed' (never deleted)
    - its still-staging chunks are superseded (can never be promoted)
    - its LIVE chunks are flagged in Postgres AND in Pinecone (confirmed
      before commit) so the content stops serving immediately

    A Pinecone failure reverts the vector flip and rolls the whole removal
    back — the URL stays active rather than half-removed.

    This is a fourth write path (alongside run_cutover/update_requirements/
    purge_university) that changes live, queryable chunk content -- flagging
    live chunks here means the next search must stop returning them as
    grounding text, same as any other live-content change. Invalidate only
    after the transaction commits, since a rollback (Pinecone failure above)
    means nothing live actually changed.
    """
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _FLAG_URL_REMOVED,
                {"master_university_id": master_university_id, "url_id": url_id},
            )
        ).first()
        if row is None:
            raise WhitelistUrlNotFoundError(url_id)
        superseded = (
            await conn.execute(
                _SUPERSEDE_URL_STAGING_CHUNKS,
                {"master_university_id": master_university_id, "url": row.url},
            )
        ).rowcount
        live_ids = list(
            (
                await conn.execute(
                    _SELECT_LIVE_URL_CHUNKS_FOR_UPDATE,
                    {"master_university_id": master_university_id, "url": row.url},
                )
            ).scalars()
        )
        if live_ids:
            await conn.execute(_FLAG_CHUNKS, {"chunk_ids": live_ids})
            statuses = {chunk_id: "flagged" for chunk_id in live_ids}
            try:
                await asyncio.to_thread(
                    cutover.apply_vector_statuses_sync, settings, statuses, True
                )
            except Exception as exc:
                # best-effort revert, then propagate: the transaction rolls
                # back so Postgres never disagrees with Pinecone
                revert = {chunk_id: "scraped" for chunk_id in live_ids}
                try:
                    await asyncio.to_thread(
                        cutover.apply_vector_statuses_sync, settings, revert, True
                    )
                    detail = "the Pinecone flip was reverted"
                except Exception as revert_exc:
                    detail = (
                        f"AND the Pinecone revert failed ({revert_exc}) — the next "
                        "cutover's consistency scan will heal the drift"
                    )
                raise RemoveCascadeError(
                    f"flagging live chunks in Pinecone failed ({exc}); the removal "
                    f"was rolled back and {detail} — retrying Remove is safe"
                ) from exc
        # commit here — Pinecone confirmed first
    if live_ids:
        # only when live content actually changed -- a URL with no live
        # chunks yet (still staging-only) has nothing stale to invalidate
        await search_cache.invalidate_university(redis, master_university_id)
    return WhitelistRemovedEntry(
        id=row.id,
        url=row.url,
        status=row.status,
        chunks_superseded=superseded,
        chunks_flagged=len(live_ids),
    )


async def restore_url(
    engine: AsyncEngine, master_university_id: str, url_id: int
) -> WhitelistRestoredEntry:
    """Restore (un-flag) a removed URL.

    Chunks are deliberately NOT resurrected: superseded/flagged content may be
    stale, so the URL simply re-enters the pipeline — its content returns with
    the next scrape + cutover (completeness enforces the re-scrape).
    """
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _RESTORE_URL,
                {"master_university_id": master_university_id, "url_id": url_id},
            )
        ).first()
    if row is None:
        raise WhitelistUrlNotFoundError(url_id)
    return WhitelistRestoredEntry(id=row.id, url=row.url, status=row.status)


async def add_urls(
    engine: AsyncEngine, master_university_id: str, urls: list[str]
) -> WhitelistResult:
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)

    async with engine.begin() as conn:
        result = await conn.execute(
            _SELECT_NORMALIZED, {"master_university_id": master_university_id}
        )
        plan = plan_additions(urls, set(result.scalars()))

        added: list[WhitelistEntry] = []
        for candidate in plan.to_add:
            row = (
                await conn.execute(
                    _INSERT_WHITELIST_URL,
                    {
                        "master_university_id": master_university_id,
                        "url": candidate.url,
                        "normalized_url": candidate.normalized_url,
                    },
                )
            ).one()
            added.append(
                WhitelistEntry(
                    id=row.id, url=candidate.url, normalized_url=candidate.normalized_url
                )
            )
    return WhitelistResult(added=added, skipped_existing=plan.skipped_existing)
