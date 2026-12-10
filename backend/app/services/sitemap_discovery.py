"""Find a university's course/fee/scholarship pages from its sitemap(s).

Pipeline (docs/adr-intake-based-courses.md, "Flow" step 1):
  robots.txt -> Sitemap: lines (fallback /sitemap.xml) -> follow sitemap indexes
  -> code pre-filter (same site, course-ish paths, no news/blog/staff/files,
  dedupe, cap) -> keyword rules classify the URL text (no AI at all, so it is
  free) -> persisted as discovery candidates. A URL with no important keyword
  is dropped, never offered for paste.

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

MAX_SITEMAPS = 40
MAX_URLS = 100_000
MAX_CANDIDATES = 1500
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
    r"course|programme|program|study|studies|academic|degree|postgrad|undergrad|graduate|"
    r"master|bachelor|doctor|phd|diploma|certificate|major|honou?rs|"
    r"fees?|tuition|cost|funding|financial|scholarship|bursar|grant|"
    r"accommodation|housing|residence|admission|apply|application|enrol|intake|deadline|"
    r"key-?dates|term-?dates|how-to-apply|international|entry|requirement|english|ielts|"
    r"toefl|visa|campus|\bmsc\b|\bma\b|\bms\b|\bmba\b|\bba\b|\bbsc\b|\bbs\b|\bbeng\b|"
    r"\bmeng\b|\bllb\b|\bllm\b|\bmres\b|\bmphil\b|\bmed\b|\bmfa\b|\bmpa\b|\bmph\b|"
    r"finance|business|engineering|computing|nursing|law|education|science|arts",
    re.IGNORECASE,
)
_EXCLUDE = re.compile(
    r"/(news|newsroom|blog|blogs|events?|calendar|staff|people|directory|profiles?|stories|story|"
    r"press|media|careers?|jobs|login|signin|search|privacy|cookies?|terms-of-use|terms-and-conditions|"
    r"sitemap|tag|tags|category|categories|alumni|alumni-news|podcasts?|videos?|gallery|galleries|"
    r"research|research-outputs?|publications?|policy|policies|faqs?|faculty|donate|giving|give|"
    r"athletics|sports|library|libraries|contact|contact-us|map|maps|archive|newsletters?|"
    r"testimonials?|webinars?|tours?|visit|open-days?|shop|store|wp-content|wp-json|feed)(/|$)|"
    r"\.(pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|pptx?|mp4|mp3|css|js|xml|json)$|/page/\d+",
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


class ClassifiedUrl(BaseModel):
    url: str
    lastmod: str | None
    category: UrlCategory
    course_name_hint: str | None


# ── rule-based classification (no AI: URL text only, free) ─────────────

_DEGREE_TOKEN = re.compile(
    r"(?:^|[-_/])(msc|ma|ms|mba|ba|bsc|bs|beng|meng|llb|llm|mres|mphil|med|mfa|mpa|mph|phd|dba|"
    r"bachelors?|masters?|diploma|certificate|degree|honou?rs|doctorate|postgraduate|undergraduate)"
    r"(?:$|[-_/])",
    re.IGNORECASE,
)
# a part of a programme (not its own page): the programme's main page already holds what we need
_SUBSECTION = re.compile(
    r"(?:^|[-_])(?:major|core|college|concentration|liberal-studies|degree|graduation|program|"
    r"programme|general-education|track|elective|minor)s?-requirements$|"
    r"(?:^|[-_])(?:minor|concentration|sample-schedule|sample-plan|sample-curriculum|"
    r"course-list|course-descriptions?|curriculum|modules?|faculty-list|outcomes)$",
    re.IGNORECASE,
)
_SCHOLARSHIP = re.compile(
    r"scholarship|bursar|funding|grants?|financial-?aid|awards?", re.IGNORECASE
)
_ACCOMMODATION = re.compile(r"accommodation|housing|residence|residential|dorm", re.IGNORECASE)
_FEES = re.compile(r"fees?|tuition|cost|price|pricing|payment", re.IGNORECASE)
_ADMISSIONS = re.compile(
    r"admission|apply|application|enrol|entry|deadline|key-?dates|term-?dates|english|ielts|"
    r"toefl|pte|requirement|how-to-apply|intake|start-?dates?",
    re.IGNORECASE,
)
_GENERAL = re.compile(
    r"international|visa|campus|student-?life|support|study-?abroad", re.IGNORECASE
)
_LISTING_LAST = re.compile(
    r"^(courses?|programs?|programmes?|a-?z|all-?(courses|programs|programmes|degrees)|"
    r"find-?a-?(course|program|programme)|degrees|majors|subjects|undergraduate|postgraduate|"
    r"graduate|academics|study|studies|(undergraduate|postgraduate|graduate)-"
    r"(courses|programs|programmes|degrees|study))$",
    re.IGNORECASE,
)


def _slug_title(segment: str) -> str | None:
    text = re.sub(r"[-_]+", " ", segment).strip()
    return text.title() if text else None


def classify_path(path: str) -> tuple[UrlCategory, str | None] | None:
    """Category (and course-name hint) from the URL path alone. None = drop the URL.
    Order matters: a programme token in the LAST segment wins over words like
    'international' that may appear inside a course name."""
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return None
    last = segments[-1]
    if _SUBSECTION.search(last):
        return None
    if _DEGREE_TOKEN.search(last) and len(segments) >= 2:
        return "course_detail", _slug_title(last)
    if _SCHOLARSHIP.search(last):
        return "scholarship", None
    if _ACCOMMODATION.search(last):
        return "accommodation", None
    if _FEES.search(last):
        return "fees", None
    if _ADMISSIONS.search(last):
        return "admissions", None
    if _LISTING_LAST.match(last):
        return "course_listing", None
    if _GENERAL.search(last):
        return "general", None
    if len(segments) >= 2 and re.search(
        r"course|programme|program|degree|academics|study|studies|major|undergrad|postgrad|graduate",
        "/".join(segments[:-1]),
        re.IGNORECASE,
    ):
        return "course_detail", _slug_title(last)
    if _SCHOLARSHIP.search(path):
        return "scholarship", None
    if _ACCOMMODATION.search(path):
        return "accommodation", None
    if _FEES.search(path):
        return "fees", None
    if _ADMISSIONS.search(path):
        return "admissions", None
    if _GENERAL.search(path):
        return "general", None
    return None


def classify_urls(entries: list[SitemapUrl]) -> list[ClassifiedUrl]:
    """Keyword rules only. A URL with no important keyword is dropped here, so it
    never reaches a run and never appears in the "needs paste" list."""
    out: list[ClassifiedUrl] = []
    for entry in entries:
        verdict = classify_path(urlsplit(entry.loc).path)
        if verdict is None:
            continue
        category, hint = verdict
        out.append(
            ClassifiedUrl(
                url=entry.loc, lastmod=entry.lastmod, category=category, course_name_hint=hint
            )
        )
    return out
