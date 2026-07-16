"""Link discovery via the Firecrawl map API.

POST /universities/{id}/discover-links returns *candidates* for an admin to
review — nothing is written to the whitelist here. Each discovered link
carries a suggested data_type (regex rules, see data_tagging.py) and whether
its normalized form is already whitelisted for the university.
"""

import asyncio
from collections import deque

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.services import universities, whitelist
from app.services.data_tagging import suggest_data_type
from app.services.urls import normalize_url

FIRECRAWL_TIMEOUT_SECONDS = 30.0
MAX_SEARCH_KEYWORDS = 5
# stale detection probes each active whitelisted URL directly (HEAD, GET
# fallback) — one cheap request per URL against the university site itself,
# run concurrently so the wall-clock cost is roughly one slowest probe
PROBE_TIMEOUT_SECONDS = 10.0
PROBE_USER_AGENT = "ShabujGlobalLinkCheck/1.0 (+admin whitelist maintenance)"
STALE_STATUS_CODES = {404, 410}  # gone for sure; 403/429/5xx are NOT proof of gone
# limit caps the final merged list, not the per-request fetch: each map
# request oversamples so dedup losses don't leave the response under-filled
FETCH_OVERSAMPLE_FACTOR = 2
FIRECRAWL_MAX_LIMIT = 5000


class LinkDiscoveryNotConfiguredError(Exception):
    def __init__(self) -> None:
        super().__init__("FIRECRAWL_API_KEY is not configured")


class LinkDiscoveryError(Exception):
    pass


class SiteUnreachableOrEmptyError(Exception):
    """Firecrawl's map found nothing beyond the seed URL itself.

    Firecrawl echoes the submitted URL back even for a domain that does not
    resolve, so a seed-only (or empty) result means the site is unreachable,
    has no discoverable links, or the URL is misspelled.
    """

    def __init__(self, site_url: str) -> None:
        super().__init__(
            f"no links found on {site_url!r} beyond the URL itself — the site is "
            "unreachable, empty, or the URL is misspelled"
        )


class DiscoveredLink(BaseModel):
    url: str
    normalized_url: str
    suggested_data_type: str | None
    already_whitelisted: bool


class StaleWhitelistedLink(BaseModel):
    """An active whitelisted URL whose direct probe confirmed it is gone."""

    id: int  # whitelist row id, so the admin can Remove it directly
    url: str
    normalized_url: str
    reason: str  # the probe evidence: "HTTP 404" / "HTTP 410" / "unreachable: ..."


class DiscoveryResult(BaseModel):
    links: list[DiscoveredLink]
    # the other direction of the sync diff: every active whitelisted URL is
    # probed directly (HEAD/GET) and listed here only when the probe CONFIRMS
    # it is gone — never inferred from absence in a capped scan. Runs for
    # keyword-filtered scans too.
    stale_whitelisted: list[StaleWhitelistedLink] = []


def parse_search_keywords(search: str | None) -> list[str]:
    """Split a comma-separated search string into clean, unique keywords.

    Raises ValueError if more than MAX_SEARCH_KEYWORDS remain after trimming
    whitespace, dropping empty segments, and deduplicating case-insensitively.
    """
    if not search:
        return []
    keywords: list[str] = []
    seen: set[str] = set()
    for raw in search.split(","):
        keyword = raw.strip()
        if keyword and keyword.lower() not in seen:
            seen.add(keyword.lower())
            keywords.append(keyword)
    if len(keywords) > MAX_SEARCH_KEYWORDS:
        raise ValueError(
            f"search accepts at most {MAX_SEARCH_KEYWORDS} comma-separated keywords, "
            f"got {len(keywords)}"
        )
    return keywords


def merge_round_robin(batches: list[list[str]]) -> list[str]:
    """Interleave per-keyword link batches fairly, deduplicating as it goes.

    Each cycle takes one not-yet-seen link (by normalized form) from every
    batch, so no keyword can crowd out the others before the limit cap.
    A batch that runs out of fresh links drops out of the rotation and its
    remaining share of the final list is redistributed to the batches that
    still have results.
    """
    seen: set[str] = set()
    merged: list[str] = []
    rotation = deque(iter(batch) for batch in batches)
    while rotation:
        links = rotation.popleft()
        for link in links:
            normalized = normalize_url(link)
            if normalized not in seen:
                seen.add(normalized)
                merged.append(link)
                rotation.append(links)  # still has fresh links: stay in rotation
                break
    return merged


async def fetch_site_links(
    settings: Settings, site_url: str, limit: int, search: str | None = None
) -> list[str]:
    if not settings.firecrawl_api_key:
        raise LinkDiscoveryNotConfiguredError()
    payload: dict[str, str | int] = {"url": site_url, "limit": limit}
    if search is not None:
        payload["search"] = search
    try:
        async with httpx.AsyncClient(timeout=FIRECRAWL_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{settings.firecrawl_base_url}/v1/map",
                json=payload,
                headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise LinkDiscoveryError(f"Firecrawl map request failed: {exc}") from exc
    body = response.json()
    links = body.get("links")
    if not isinstance(links, list):
        raise LinkDiscoveryError("Firecrawl map response has no 'links' array")
    return [link for link in links if isinstance(link, str)]


async def probe_url_liveness(client: httpx.AsyncClient, url: str) -> str | None:
    """None = the page answered (alive); a string = confirmed-stale reason.

    Classification is deliberately conservative — only positive evidence of
    "gone" counts:
    - HTTP 404/410 -> stale ("HTTP <code>")
    - connection-level failure (DNS, refused) that persists on a retry
      -> stale ("unreachable: ...")
    - 403/429/5xx (bot walls, rate limits, hiccups) and read timeouts
      (slow is not gone) -> alive
    HEAD is tried first; servers that reject HEAD (405/501) get a GET.
    """
    try:
        status = (await client.head(url)).status_code
        if status in (405, 501):  # HEAD not supported — ask properly
            status = (await client.get(url)).status_code
    except httpx.ConnectError:
        try:
            status = (await client.get(url)).status_code
        except httpx.ConnectError as retry_exc:
            return f"unreachable: {retry_exc}"  # confirmed twice
        except httpx.HTTPError:
            return None  # answered at the transport level on retry — not gone
    except httpx.HTTPError:
        return None  # timeouts/read errors: no evidence the page is gone
    return f"HTTP {status}" if status in STALE_STATUS_CODES else None


async def find_stale_whitelisted(
    engine: AsyncEngine, master_university_id: str
) -> list[StaleWhitelistedLink]:
    """Probe every active whitelisted URL concurrently; return the confirmed-gone ones."""
    entries = await whitelist.get_active_whitelist_entries(engine, master_university_id)
    if not entries:
        return []
    async with httpx.AsyncClient(
        timeout=PROBE_TIMEOUT_SECONDS,
        follow_redirects=True,
        headers={"User-Agent": PROBE_USER_AGENT},
    ) as client:
        reasons = await asyncio.gather(
            *(probe_url_liveness(client, entry.url) for entry in entries)
        )
    return [
        StaleWhitelistedLink(
            id=entry.id, url=entry.url, normalized_url=entry.normalized_url, reason=reason
        )
        for entry, reason in zip(entries, reasons, strict=True)
        if reason is not None
    ]


async def discover_links(
    engine: AsyncEngine,
    settings: Settings,
    master_university_id: str,
    site_url: str,
    limit: int,
    search: str | None = None,
) -> DiscoveryResult:
    if not await universities.university_exists(engine, master_university_id):
        raise universities.UniversityNotFoundError(master_university_id)

    fetch_limit = min(limit * FETCH_OVERSAMPLE_FACTOR, FIRECRAWL_MAX_LIMIT)
    keywords = parse_search_keywords(search)
    if keywords:
        # one map request per keyword, concurrently; interleaved round-robin
        # so every keyword gets a fair share of the capped response
        per_keyword = await asyncio.gather(
            *(
                fetch_site_links(settings, site_url, fetch_limit, search=keyword)
                for keyword in keywords
            )
        )
        links = merge_round_robin(per_keyword)
    else:
        links = await fetch_site_links(settings, site_url, fetch_limit)

    normalized_seed = normalize_url(site_url)
    if all(normalize_url(link) == normalized_seed for link in links):  # true for [] too
        raise SiteUnreachableOrEmptyError(site_url)

    whitelisted = await whitelist.get_normalized_whitelist(engine, master_university_id)

    discovered: list[DiscoveredLink] = []
    seen: set[str] = set()
    for link in links:
        if len(discovered) == limit:
            break
        normalized = normalize_url(link)
        if normalized in seen:
            continue
        seen.add(normalized)
        discovered.append(
            DiscoveredLink(
                url=link,
                normalized_url=normalized,
                suggested_data_type=suggest_data_type(link),
                already_whitelisted=normalized in whitelisted,
            )
        )

    # the other direction of the sync diff: probe each active whitelisted URL
    # directly — absence from a capped scan proves nothing, a probe does
    stale = await find_stale_whitelisted(engine, master_university_id)

    return DiscoveryResult(links=discovered, stale_whitelisted=stale)
