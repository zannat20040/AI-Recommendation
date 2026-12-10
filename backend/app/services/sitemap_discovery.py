"""Find a university's course/fee/scholarship pages from its sitemap(s).

Pipeline (docs/adr-intake-based-courses.md, "Flow" step 1):
  robots.txt -> Sitemap: lines (fallback /sitemap.xml) -> follow sitemap indexes
  -> code pre-filter (same site, course-ish paths, no news/blog/staff/files,
  dedupe, cap) -> AI classifies the URL LIST ONLY (never page content, so it is
  cheap) -> persisted as discovery candidates.

Hallucination-proof by construction: the model is shown NUMBERED urls and
answers with indexes, so it can never introduce a URL that is not in the
sitemap; an out-of-range or duplicate index is simply dropped.

Pure/parsing helpers live here; persistence and the admin flow are in
course_discovery.py.
"""

import gzip
import io
import re
import zlib
from typing import Literal, Protocol
from urllib.parse import urlsplit, urlunsplit

from lxml import etree
from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM

MAX_SITEMAPS = 40
MAX_URLS = 100_000
MAX_CANDIDATES = 1500
CLASSIFY_BATCH_SIZE = 120
MAX_SITEMAP_BYTES = 20 * 1024 * 1024

UrlCategory = Literal[
    "course_detail",
    "course_listing",
    "fees",
    "scholarship",
    "accommodation",
    "admissions",
    "general",
    "other",
]

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


class BytesFetcher(Protocol):
    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]: ...


class SitemapUrl(BaseModel):
    loc: str
    lastmod: str | None = None


class SitemapContent(BaseModel):
    urls: list[SitemapUrl] = Field(default_factory=list)
    children: list[str] = Field(default_factory=list)


class SitemapCollection(BaseModel):
    urls: list[SitemapUrl]
    sitemaps_fetched: int
    truncated: bool
    found_sitemap: bool


# ── parsing ───────────────────────────────────────────────────────────


def robots_sitemaps(robots_text: str) -> list[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(r"(?im)^\s*sitemap:\s*(\S+)\s*$", robots_text)
    ]


def parse_sitemap_xml(content: bytes) -> SitemapContent:
    """urlset -> urls, sitemapindex -> children. XXE-safe parser (no entity
    resolution, no network). Anything unparseable yields an empty result."""
    if content[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(content)) as handle:
                content = handle.read(MAX_SITEMAP_BYTES + 1)
        except (OSError, EOFError, zlib.error):
            return SitemapContent()
    if len(content) > MAX_SITEMAP_BYTES:
        return SitemapContent()
    try:
        root = etree.fromstring(content, parser=_PARSER)
    except etree.XMLSyntaxError:
        return SitemapContent()
    kind = etree.QName(root).localname if isinstance(root.tag, str) else ""

    def text_of(node: etree._Element, name: str) -> str | None:
        for child in node:
            if isinstance(child.tag, str) and etree.QName(child).localname == name:
                return (child.text or "").strip() or None
        return None

    out = SitemapContent()
    for node in root:
        if not isinstance(node.tag, str):
            continue
        loc = text_of(node, "loc")
        if not loc:
            continue
        if kind == "sitemapindex":
            out.children.append(loc)
        elif kind == "urlset":
            out.urls.append(SitemapUrl(loc=loc, lastmod=text_of(node, "lastmod")))
    return out


# ── collection ────────────────────────────────────────────────────────


def _origin(base_url: str) -> str:
    parts = urlsplit(base_url if "//" in base_url else f"https://{base_url}")
    return f"{parts.scheme}://{parts.netloc}"


async def collect_sitemap_urls(
    fetcher: BytesFetcher,
    base_url: str,
    *,
    max_sitemaps: int = MAX_SITEMAPS,
    max_urls: int = MAX_URLS,
) -> SitemapCollection:
    origin = _origin(base_url)
    status, body = await fetcher.fetch_bytes(f"{origin}/robots.txt")
    queue = robots_sitemaps(body.decode("utf-8", errors="replace")) if status == 200 else []
    if not queue:
        queue = [f"{origin}/sitemap.xml", f"{origin}/sitemap_index.xml"]
    seen_sitemaps: set[str] = set()
    urls: list[SitemapUrl] = []
    fetched = 0
    truncated = False
    found = False
    while queue:
        sitemap = queue.pop(0)
        if sitemap in seen_sitemaps:
            continue
        if fetched >= max_sitemaps:
            truncated = True
            break
        seen_sitemaps.add(sitemap)
        status, content = await fetcher.fetch_bytes(sitemap)
        if status != 200 or not content:
            continue
        fetched += 1
        parsed = parse_sitemap_xml(content)
        if parsed.urls or parsed.children:
            found = True
        queue.extend(child for child in parsed.children if child not in seen_sitemaps)
        urls.extend(parsed.urls)
        if len(urls) >= max_urls:
            truncated = True
            urls = urls[:max_urls]
            break
    return SitemapCollection(
        urls=urls, sitemaps_fetched=fetched, truncated=truncated, found_sitemap=found
    )


# ── code pre-filter ───────────────────────────────────────────────────

_INCLUDE = re.compile(
    r"course|programme|program|study|postgraduate|undergraduate|master|degree|bachelor|"
    r"fees?|tuition|scholarship|bursar|accommodation|housing|admission|apply|application|"
    r"international|entry|requirement|campus|msc|mba|\bba\b|\bbsc\b|llb|finance",
    re.IGNORECASE,
)
_EXCLUDE = re.compile(
    r"/(news|blog|blogs|events?|staff|people|profiles?|stories|story|press|media|careers?|"
    r"jobs|login|search|privacy|cookies?|terms|sitemap|tag|tags|category|categories|"
    r"alumni-news|podcast|video|videos|gallery|research-outputs?|publications?)(/|$)|"
    r"\.(pdf|jpe?g|png|gif|svg|zip|docx?|xlsx?|pptx?|mp4|css|js)$|/page/\d+",
    re.IGNORECASE,
)


def normalize_candidate(url: str) -> str:
    """Scheme+host lowercased, fragment and query dropped, trailing slash trimmed."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def _bare_host(host: str) -> str:
    return host.lower().removeprefix("www.")


def _same_site(url_host: str, base_host: str) -> bool:
    url_bare, base_bare = _bare_host(url_host), _bare_host(base_host)
    return url_bare == base_bare or url_bare.endswith("." + base_bare)


_GENERAL_HINT = re.compile(
    r"fees?|tuition|scholarship|bursar|accommodation|housing|admission|entry|requirement|"
    r"international|key-?dates|term-?dates|how-to-apply|deadline|english-language",
    re.IGNORECASE,
)
GENERAL_RESERVED = 300


def prefilter_urls(
    entries: list[SitemapUrl], base_url: str, *, cap: int = MAX_CANDIDATES
) -> list[SitemapUrl]:
    base_host = urlsplit(_origin(base_url)).netloc
    best: dict[str, tuple[int, SitemapUrl]] = {}
    for entry in entries:
        normalized = normalize_candidate(entry.loc)
        parts = urlsplit(normalized)
        if parts.scheme not in ("http", "https") or not _same_site(parts.netloc, base_host):
            continue
        if _EXCLUDE.search(parts.path):
            continue
        score = len(_INCLUDE.findall(parts.path))
        if score == 0:
            continue
        if normalized not in best or score > best[normalized][0]:
            best[normalized] = (score, SitemapUrl(loc=normalized, lastmod=entry.lastmod))
    ranked = sorted(best.values(), key=lambda item: (-item[0], len(item[1].loc), item[1].loc))
    ordered = [entry for _, entry in ranked]
    general = [e for e in ordered if _GENERAL_HINT.search(urlsplit(e.loc).path)]
    # shortest first: /fees and /accommodation are the pages that matter
    reserved = sorted(general, key=lambda e: (len(e.loc), e.loc))[: min(GENERAL_RESERVED, cap // 3)]
    kept = {e.loc for e in reserved}
    rest = [e for e in ordered if e.loc not in kept][: cap - len(reserved)]
    chosen = kept | {e.loc for e in rest}
    return [e for e in ordered if e.loc in chosen]


# ── AI classification (URL list only, index-based) ────────────────────


class UrlLabel(BaseModel):
    index: int
    category: UrlCategory
    course_name_hint: str | None = None


class UrlLabelBatch(BaseModel):
    items: list[UrlLabel]


class ClassifiedUrl(BaseModel):
    url: str
    lastmod: str | None
    category: UrlCategory
    course_name_hint: str | None


CLASSIFY_SYSTEM_PROMPT = (
    "You classify web page URLs from one university's website, using ONLY the URL text (you cannot see the pages).\n"  # noqa: E501
    "You receive a numbered list. Return an item for each URL you can classify, using the same index. Categories:\n"  # noqa: E501
    "- course_detail: the MAIN page of ONE degree programme (the page a prospective student lands on for that programme, e.g. /courses/business/msc-management or /academics/programs/accountancy)\n"  # noqa: E501
    "- course_listing: a page listing many courses (subject area, A-Z, all postgraduate courses)\n"
    "- fees: tuition fees / funding / cost pages\n"
    "- scholarship: scholarships, bursaries, discounts\n"
    "- accommodation: housing / accommodation / living costs\n"
    "- admissions: how to apply, entry requirements, English requirements, deadlines, international admissions\n"  # noqa: E501
    "- general: other student-facing information about studying here (campus, visas, support)\n"
    "- other: anything else, or you cannot tell\n"
    "For course_detail ONLY, also give course_name_hint: the course name as best you can read it from the URL slug (e.g. MSc Management), else null.\n"  # noqa: E501
    "Be STRICT with course_detail. It must be the programme's own overview page, "
    "not a part of it. A URL that continues below a programme's page with an extra "
    "section (requirements, core or liberal-studies requirements, curriculum, modules, "
    "course list, sample schedule, concentration, track, faculty, outcomes) is NOT "
    "course_detail: label it other. A minor, certificate add-on or concentration that "
    "only exists inside another programme is also other. When unsure whether a URL is a "
    "programme's main page or one of its sub-sections, choose other.\n"
    "Never invent an index. Skip URLs you cannot judge rather than guessing."
)


async def classify_urls(llm: StructuredLLM, entries: list[SitemapUrl]) -> list[ClassifiedUrl]:
    """Index-based: the model answers with positions in the numbered list, so a
    URL that is not in `entries` can never come back. Out-of-range and repeated
    indexes are dropped. LLMRateLimitError propagates to the caller."""
    out: list[ClassifiedUrl] = []
    for start in range(0, len(entries), CLASSIFY_BATCH_SIZE):
        batch = entries[start : start + CLASSIFY_BATCH_SIZE]
        listing = "\n".join(f"{i}: {entry.loc}" for i, entry in enumerate(batch))
        result = await llm.generate_structured(
            system=CLASSIFY_SYSTEM_PROMPT,
            user=f"URLs:\n{listing}",
            schema=UrlLabelBatch,
        )
        taken: set[int] = set()
        for label in result.items:
            if not 0 <= label.index < len(batch) or label.index in taken:
                continue
            taken.add(label.index)
            entry = batch[label.index]
            out.append(
                ClassifiedUrl(
                    url=entry.loc,
                    lastmod=entry.lastmod,
                    category=label.category,
                    course_name_hint=(
                        (label.course_name_hint or "").strip() or None
                        if label.category == "course_detail"
                        else None
                    ),
                )
            )
    return out
