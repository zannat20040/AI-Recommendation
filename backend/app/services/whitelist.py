from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import universities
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


class WhitelistRemovedEntry(BaseModel):
    id: int
    url: str
    status: str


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


async def get_normalized_whitelist(engine: AsyncEngine, master_university_id: str) -> set[str]:
    async with engine.connect() as conn:
        result = await conn.execute(
            _SELECT_NORMALIZED, {"master_university_id": master_university_id}
        )
        return set(result.scalars())


async def flag_url_removed(
    engine: AsyncEngine, master_university_id: str, url_id: int
) -> WhitelistRemovedEntry:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                _FLAG_URL_REMOVED,
                {"master_university_id": master_university_id, "url_id": url_id},
            )
        ).first()
    if row is None:
        raise WhitelistUrlNotFoundError(url_id)
    return WhitelistRemovedEntry(id=row.id, url=row.url, status=row.status)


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
