"""Direct-probe staleness detection for active whitelisted URLs.

The other direction of link_discovery.py's sync diff: absence from a
capped Firecrawl map scan proves nothing about a whitelisted URL (it may
simply be outside the scan's limit), so every active whitelisted URL is
instead probed directly (HEAD, GET fallback) and only listed here when the
probe CONFIRMS it is gone.
"""

import asyncio

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import whitelist

# stale detection probes each active whitelisted URL directly (HEAD, GET
# fallback) — one cheap request per URL against the university site itself,
# run concurrently so the wall-clock cost is roughly one slowest probe
PROBE_TIMEOUT_SECONDS = 10.0
PROBE_USER_AGENT = "ShabujGlobalLinkCheck/1.0 (+admin whitelist maintenance)"
STALE_STATUS_CODES = {404, 410}  # gone for sure; 403/429/5xx are NOT proof of gone


class StaleWhitelistedLink(BaseModel):
    """An active whitelisted URL whose direct probe confirmed it is gone."""

    id: int  # whitelist row id, so the admin can Remove it directly
    url: str
    normalized_url: str
    reason: str  # the probe evidence: "HTTP 404" / "HTTP 410" / "unreachable: ..."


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
