"""Page fetcher: HTML->text, thin-content detection, robots, safety, retries."""

import asyncio

import httpx
import pytest

from app.services import page_fetch
from app.services.page_fetch import (
    MIN_KEYWORD_HITS,
    HttpxPageFetcher,
    assess_content,
    html_to_text,
    keyword_hits,
)

_COURSE_BODY = (
    "<h1>MSc Accounting and Finance</h1>"
    "<p>This one-year programme has an October intake and a February intake. "
    "Tuition fees are listed below. Entry requirements: a 2:2 degree. IELTS 6.0 is needed. "
    "You can apply online and the application deadline is in January. Scholarships and "
    "accommodation are available at our London campus. " + "Modules cover reporting. " * 30 + "</p>"
)


def _page(body: str, head: str = "") -> str:
    return f"<html><head><title>x</title>{head}</head><body>{body}</body></html>"


def test_html_to_text_keeps_structure_and_drops_chrome() -> None:
    html = _page(
        "<nav>Home Courses Contact</nav><header>Site banner</header>"
        "<main><h1>MBA</h1><p>Intro paragraph.</p><ul><li>First</li><li>Second</li></ul>"
        "<table><tr><th>Fee</th><td>12000</td></tr></table></main>"
        "<footer>Copyright</footer><script>var secret = 1;</script><style>p{}</style>"
    )
    text = html_to_text(html * 1)
    assert "# MBA" in text and "- First" in text and "- Second" in text
    assert "Fee | 12000" in text.replace(" |  ", " | ") or "Fee" in text and "12000" in text
    for noise in ("Home Courses", "Site banner", "Copyright", "secret", "p{}"):
        assert noise not in text


def test_html_to_text_handles_empty_and_garbage() -> None:
    assert html_to_text("") == ""
    assert html_to_text("   ") == ""
    assert isinstance(html_to_text("<<<not html>>>"), str)


def test_assess_content_flags_thin_pages() -> None:
    assert assess_content("short") == "too_short"
    assert assess_content("lorem ipsum " * 200) is None
    assert assess_content(html_to_text(_page(_COURSE_BODY))) is None


def test_content_hash_ignores_whitespace_and_case() -> None:
    assert page_fetch.content_hash("A  b\nC") == page_fetch.content_hash("a b c")
    assert page_fetch.content_hash("a b c") != page_fetch.content_hash("a b d")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://127.0.0.1/x", False),
        ("http://10.0.0.5/x", False),
        ("http://192.168.1.1/", False),
        ("http://169.254.169.254/latest/meta-data", False),
        ("http://localhost:8000/", False),
        ("http://[::1]/", False),
        ("ftp://example.com/file", False),
        ("file:///etc/passwd", False),
        ("not a url", False),
        ("https://93.184.216.34/page", True),
    ],
)
def test_is_public_http_url(url: str, expected: bool) -> None:
    assert asyncio.run(page_fetch.is_public_http_url(url)) is expected


def _fetcher(handler, **kwargs) -> HttpxPageFetcher:  # type: ignore[no-untyped-def]
    return HttpxPageFetcher(
        transport=httpx.MockTransport(handler),
        min_interval=0,
        check_public=False,
        retry_waits=(0, 0),
        **kwargs,
    )


def _fetch(handler, url: str = "https://uni.example/course", **kwargs):  # type: ignore[no-untyped-def]
    async def run():  # type: ignore[no-untyped-def]
        async with _fetcher(handler, **kwargs) as fetcher:
            return await fetcher.fetch(url)

    return asyncio.run(run())


def _ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    return httpx.Response(
        200, text=_page(_COURSE_BODY), headers={"content-type": "text/html; charset=utf-8"}
    )


def test_fetch_ok_returns_text_and_hash() -> None:
    result = _fetch(_ok)
    assert result.kind == "ok" and result.status_code == 200
    assert "MSc Accounting and Finance" in result.text and result.content_hash


def test_fetch_thin_page_is_reported_not_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, text=_page("<div id='root'></div>"), headers={"content-type": "text/html"}
        )

    result = _fetch(handler)
    assert result.kind == "thin" and result.reason == "too_short"


def test_fetch_respects_robots_disallow() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /course")
        raise AssertionError("must not fetch a disallowed page")

    result = _fetch(handler)
    assert result.kind == "blocked" and result.reason == "blocked_by_robots"


def test_unreachable_robots_means_no_restrictions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            raise httpx.ConnectError("boom")
        return _ok(request)

    assert _fetch(handler).kind == "ok"


@pytest.mark.parametrize(
    "status,kind",
    [
        (404, "gone"),
        (410, "gone"),
        (403, "blocked"),
        (429, "blocked"),
        (401, "blocked"),
        (400, "error"),
    ],
)
def test_fetch_status_classification(status: int, kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(status, text="nope")

    result = _fetch(handler)
    assert result.kind == kind and result.status_code == status


def test_transient_errors_are_retried_then_succeed() -> None:
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits["n"] += 1
        return httpx.Response(503) if hits["n"] < 3 else _ok(request)

    assert _fetch(handler).kind == "ok" and hits["n"] == 3


def test_persistent_server_error_gives_up_with_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(500)

    result = _fetch(handler)
    assert result.kind == "error" and result.reason == "http_500"


def test_timeout_is_classified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ReadTimeout("slow")

    result = _fetch(handler)
    assert result.kind == "error" and result.reason == "timeout"


def test_non_html_content_is_thin_not_parsed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})

    result = _fetch(handler)
    assert result.kind == "thin" and result.reason == "non_html"


def test_unsafe_url_is_refused_before_any_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be made")

    async def run():  # type: ignore[no-untyped-def]
        async with HttpxPageFetcher(transport=httpx.MockTransport(handler)) as fetcher:
            return await fetcher.fetch("http://169.254.169.254/latest/meta-data")

    result = asyncio.run(run())
    assert result.kind == "error" and result.reason == "unsafe_url"


def test_body_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_fetch, "MAX_BODY_BYTES", 2000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text=_page("<p>" + "tuition fees " * 5000 + "</p>"),
            headers={"content-type": "text/html"},
        )

    result = _fetch(handler)
    assert len(result.text) < 4000


def test_decode_body_prefers_valid_utf8_over_wrong_declared_charset() -> None:
    from app.services.page_fetch import decode_body

    raw = "BA — 1-Year £".encode()
    assert decode_body(raw, "iso-8859-1") == "BA — 1-Year £"
    assert decode_body("café".encode("latin-1"), "iso-8859-1") == "café"
    assert decode_body(b"abc", "no-such-charset") == "abc"


def test_keyword_hits_separates_course_pages_from_menu_pages() -> None:
    menu = "Skip to main content Request Info Apply Search Menu Academics Programs Visit Give"
    course = (
        "Bachelor of Science in Accountancy. Duration four years full-time. "
        "Tuition fees per credit. Entry requirements: IELTS 6.5. Intake: Fall semester."
    )
    assert keyword_hits(menu) < MIN_KEYWORD_HITS
    assert keyword_hits(course) >= MIN_KEYWORD_HITS
    # whole words only: "terminal" must not count as "term"
    assert keyword_hits("terminal majority certification") == 0
