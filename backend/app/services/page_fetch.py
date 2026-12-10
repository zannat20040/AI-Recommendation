"""Light page fetcher for the intake-course flow (docs/adr-intake-based-courses.md).

Deliberately NO headless browser and NO paid scraping API: plain httpx plus a
small lxml-based HTML -> text converter (lxml is already in the image via
python-docx). A page that comes back empty/thin (JS-rendered, bot-protected,
login wall) is NOT an error to fight: it is reported as `thin`/`blocked`, the
caller leaves the data blank and asks a human to paste the page text.

Politeness: honest generic User-Agent, robots.txt honoured, per-host minimum
interval, bounded body size, bounded retries. SSRF guard: only public http(s)
hosts (a sitemap or admin-supplied URL must never make the server call an
internal address).

PageFetcher is a Protocol so a different provider can be swapped in later
(the existing Firecrawl whitelist scrape is untouched).
"""

import asyncio
import hashlib
import ipaddress
import re
import socket
import time
from typing import Literal, Protocol
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from lxml import etree
from lxml import html as lxml_html
from pydantic import BaseModel

USER_AGENT = "CourseInfoBot/1.0 (university course information refresh)"
FETCH_TIMEOUT_SECONDS = 20.0
MAX_BODY_BYTES = 3 * 1024 * 1024
MIN_HOST_INTERVAL_SECONDS = 1.0
MAX_ATTEMPTS = 3
RETRY_WAITS_SECONDS = (1.5, 4.0)
_RETRY_STATUSES = {408, 500, 502, 503, 504}
_BLOCKED_STATUSES = {401, 403, 429}
_GONE_STATUSES = {404, 410}

FetchKind = Literal["ok", "thin", "blocked", "gone", "error"]


def decode_body(body: bytes, declared: str | None) -> str:
    """UTF-8 first. Some servers declare ISO-8859-1/cp1252 in the header while
    the page really is UTF-8, which turns an em dash into "â€”".
    Bytes that are valid UTF-8 are almost never anything else, so a clean strict
    UTF-8 decode wins over the declared charset."""
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return body.decode(declared or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


class FetchResult(BaseModel):
    url: str
    final_url: str | None = None
    kind: FetchKind
    status_code: int | None = None
    text: str = ""
    content_hash: str | None = None
    # why this needs a human: too_short | blocked_by_robots |
    # blocked_http_403 | non_html | timeout | http_500 ...
    reason: str | None = None


class PageFetcher(Protocol):
    async def fetch(self, url: str) -> FetchResult: ...

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]: ...


# ── URL safety ────────────────────────────────────────────────────────


def _is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def is_public_http_url(url: str) -> bool:
    """http(s) only, and every address the host resolves to must be public."""
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host.lower() in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False
    try:
        ipaddress.ip_address(host)
        return _is_public_ip(host)
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(infos) and all(_is_public_ip(info[4][0]) for info in infos)


# ── HTML -> text ──────────────────────────────────────────────────────

_DROP_TAGS = (
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "iframe",
    "form",
    "nav",
    "footer",
    "header",
    "aside",
    "button",
    "select",
    "head",
)
_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "ul",
    "ol",
    "dl",
    "dt",
    "dd",
    "table",
    "tr",
    "blockquote",
    "br",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}
_HEADINGS = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "h5": "##### ", "h6": "###### "}
_MIN_MAIN_CHARS = 300


def _walk(node: etree._Element, out: list[str]) -> None:
    tag = node.tag if isinstance(node.tag, str) else ""
    if tag in _HEADINGS:
        out.append("\n" + _HEADINGS[tag])
    elif tag == "li":
        out.append("\n- ")
    elif tag in _BLOCK_TAGS:
        out.append("\n")
    elif tag in ("td", "th"):
        out.append(" | ")
    if node.text:
        out.append(node.text)
    for child in node:
        _walk(child, out)
        if child.tail:
            out.append(child.tail)
    if tag in _HEADINGS or tag in _BLOCK_TAGS:
        out.append("\n")


def _squeeze(text: str) -> str:
    text = text.replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def html_to_text(raw_html: str) -> str:
    """Readable plain text (headings as '#', list items as '- ', table cells
    separated by '|'). Prefers <main>/<article> when it holds real content."""
    if not raw_html.strip():
        return ""
    try:
        root = lxml_html.fromstring(raw_html)
    except (etree.ParserError, ValueError):
        return ""
    for element in list(root.iter(*_DROP_TAGS)):
        if element is not root:
            element.drop_tree()
    body = root.find("body") if root.tag == "html" else root
    scope = body if body is not None else root
    for selector in ("main", "article"):
        found = scope.find(f".//{selector}")
        if found is not None and len(found.text_content().strip()) >= _MIN_MAIN_CHARS:
            scope = found
            break
    parts: list[str] = []
    _walk(scope, parts)
    return _squeeze("".join(parts))


# ── thin-content detection (code, never AI) ───────────────────────────


def assess_content(text: str, *, min_chars: int = 600) -> str | None:
    """None = enough text to read; otherwise the reason it is thin. Only the
    length is checked: a keyword list wrongly rejected real US program pages
    (they have no "tuition" or "intake" words), and the extraction step already
    returns nothing for a page that holds no course."""
    if len(text) < min_chars:
        return "too_short"
    return None


# A page must mention at least MIN_KEYWORD_HITS DIFFERENT words from this list to be
# worth reading. The list is deliberately huge (UK, US, Australian and Canadian
# wording) so a real course/fees/admissions page can never miss it, while a page of
# menus, an events page or a news item hits almost none. Generic menu words
# ("apply", "programs", "academics") are left out on purpose.
COURSE_KEYWORDS: tuple[str, ...] = (
    "tuition", "fee", "fees", "intake", "intakes", "duration", "credit", "credits",
    "credit hours", "ects", "degree", "degrees", "bachelor", "bachelors", "master",
    "masters", "undergraduate", "postgraduate", "graduate", "doctoral", "doctorate",
    "phd", "diploma", "certificate", "honours", "honors", "major", "minor", "curriculum",
    "syllabus", "module", "modules", "semester", "semesters", "quarter", "trimester",
    "academic year", "term", "start date", "start dates", "starts in", "commence",
    "ielts", "toefl", "pte", "duolingo", "gpa", "cgpa", "gre", "gmat", "sat", "act",
    "entry requirements", "admission requirements", "admissions requirements",
    "english language", "english proficiency", "minimum score", "application deadline",
    "deadline", "deadlines", "scholarship", "scholarships", "bursary", "bursaries",
    "financial aid", "funding", "accommodation", "housing", "campus", "full-time",
    "full time", "part-time", "part time", "online", "on-campus", "study mode", "course",
    "courses", "programme", "program", "career", "careers", "graduates", "prerequisite",
    "prerequisites", "coursework", "thesis", "dissertation", "capstone", "internship",
    "placement", "co-op", "tuition fee", "per credit", "per year", "per term", "visa",
    "international students", "home students", "overseas", "ucas", "grade", "grades",
    "transcript", "transcripts", "waiver", "faculty of", "school of", "college of",
    "department of", "learning outcomes", "how to apply", "required documents",
)  # fmt: skip
MIN_KEYWORD_HITS = 3
_KEYWORD_PATTERN = re.compile(
    r"(?<![a-z])(?:"
    + "|".join(re.escape(k) for k in sorted(COURSE_KEYWORDS, key=len, reverse=True))
    + r")(?![a-z])",
    re.IGNORECASE,
)


def keyword_hits(text: str) -> int:
    """How many different important keywords the page text contains."""
    return len({m.group(0).lower() for m in _KEYWORD_PATTERN.finditer(text)})


def content_hash(text: str) -> str:
    normalized = " ".join(text.split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# ── fetcher ───────────────────────────────────────────────────────────


class HttpxPageFetcher:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        min_interval: float = MIN_HOST_INTERVAL_SECONDS,
        respect_robots: bool = True,
        check_public: bool = True,
        retry_waits: tuple[float, ...] = RETRY_WAITS_SECONDS,
    ) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=FETCH_TIMEOUT_SECONDS,
            follow_redirects=True,
            max_redirects=5,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        )
        self._min_interval = min_interval
        self._respect_robots = respect_robots
        self._check_public = check_public
        self._retry_waits = retry_waits
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "HttpxPageFetcher":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _throttle(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._min_interval - (time.monotonic() - self._last_hit.get(host, 0.0))
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_hit[host] = time.monotonic()

    async def _allowed_by_robots(self, url: str) -> bool:
        if not self._respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser: RobotFileParser | None = None
            try:
                await self._throttle(parts.netloc)
                response = await self._client.get(f"{origin}/robots.txt")
                if response.status_code == 200:
                    parser = RobotFileParser()
                    parser.parse(response.text.splitlines())
            except httpx.HTTPError:
                parser = None  # robots unreachable: treated as no restrictions
            self._robots[origin] = parser
        parser = self._robots[origin]
        return True if parser is None else parser.can_fetch(USER_AGENT, url)

    async def _get_limited(self, url: str) -> tuple[httpx.Response, bytes]:
        async with self._client.stream("GET", url) as response:
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BODY_BYTES:
                    break
            return response, bytes(body[:MAX_BODY_BYTES])

    async def fetch(self, url: str) -> FetchResult:
        if self._check_public and not await is_public_http_url(url):
            return FetchResult(url=url, kind="error", reason="unsafe_url")
        if not await self._allowed_by_robots(url):
            return FetchResult(url=url, kind="blocked", reason="blocked_by_robots")
        host = urlsplit(url).netloc
        last_reason = "unknown"
        for attempt in range(MAX_ATTEMPTS):
            await self._throttle(host)
            try:
                response, body = await self._get_limited(url)
            except httpx.TimeoutException:
                last_reason = "timeout"
            except httpx.HTTPError as exc:
                last_reason = f"network_{type(exc).__name__}"
            else:
                status = response.status_code
                if status in _GONE_STATUSES:
                    return FetchResult(
                        url=url, kind="gone", status_code=status, reason=f"http_{status}"
                    )
                if status in _BLOCKED_STATUSES:
                    return FetchResult(
                        url=url, kind="blocked", status_code=status, reason=f"blocked_http_{status}"
                    )
                if status not in _RETRY_STATUSES and status >= 400:
                    return FetchResult(
                        url=url, kind="error", status_code=status, reason=f"http_{status}"
                    )
                if status < 400:
                    return self._build_ok(url, response, body)
                last_reason = f"http_{status}"
            if attempt < len(self._retry_waits):
                await asyncio.sleep(self._retry_waits[attempt])
        return FetchResult(url=url, kind="error", reason=last_reason)

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]:
        """Raw body for non-HTML resources (robots.txt, sitemap XML). Same
        safety, throttling and size cap as fetch(); (None, b"") on any failure."""
        if self._check_public and not await is_public_http_url(url):
            return None, b""
        await self._throttle(urlsplit(url).netloc)
        try:
            response, body = await self._get_limited(url)
        except httpx.HTTPError:
            return None, b""
        return response.status_code, body

    @staticmethod
    def _build_ok(url: str, response: httpx.Response, body: bytes) -> FetchResult:
        content_type = response.headers.get("content-type", "").lower()
        if content_type and "html" not in content_type and "xml" not in content_type:
            return FetchResult(
                url=url,
                final_url=str(response.url),
                kind="thin",
                status_code=response.status_code,
                reason="non_html",
            )
        text = html_to_text(decode_body(body, response.charset_encoding))
        reason = assess_content(text)
        return FetchResult(
            url=url,
            final_url=str(response.url),
            kind="thin" if reason else "ok",
            status_code=response.status_code,
            text=text,
            content_hash=content_hash(text) if text else None,
            reason=reason,
        )
