"""Sitemap discovery: parsing, collection, pre-filter, index-based classification."""

import asyncio
import gzip

import pytest

from app.services.sitemap_discovery import (
    SitemapUrl,
    UrlLabel,
    UrlLabelBatch,
    classify_urls,
    collect_sitemap_urls,
    normalize_candidate,
    parse_sitemap_xml,
    prefilter_urls,
    robots_sitemaps,
)

_URLSET = b"""<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://bil.ac.uk/courses/business/msc-management</loc><lastmod>2026-11-01</lastmod></url>
  <url><loc>https://bil.ac.uk/news/open-day</loc></url>
</urlset>"""

_INDEX = b"""<?xml version="1.0"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://bil.ac.uk/sm-courses.xml</loc></sitemap>
  <sitemap><loc>https://bil.ac.uk/sm-other.xml</loc></sitemap>
</sitemapindex>"""


def test_parse_urlset_and_index() -> None:
    urlset = parse_sitemap_xml(_URLSET)
    assert [u.loc for u in urlset.urls] == [
        "https://bil.ac.uk/courses/business/msc-management",
        "https://bil.ac.uk/news/open-day",
    ]
    assert urlset.urls[0].lastmod == "2026-11-01" and urlset.urls[1].lastmod is None
    index = parse_sitemap_xml(_INDEX)
    assert index.children == ["https://bil.ac.uk/sm-courses.xml", "https://bil.ac.uk/sm-other.xml"]
    assert index.urls == []


def test_parse_gzip_garbage_and_oversize() -> None:
    assert len(parse_sitemap_xml(gzip.compress(_URLSET)).urls) == 2
    assert parse_sitemap_xml(b"not xml at all").urls == []
    assert parse_sitemap_xml(b"\x1f\x8bbroken").urls == []
    assert parse_sitemap_xml(b"").urls == []


def test_parse_ignores_external_entities() -> None:
    evil = b"""<?xml version="1.0"?>
<!DOCTYPE urlset [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://bil.ac.uk/courses/&xxe;</loc></url>
</urlset>"""
    parsed = parse_sitemap_xml(evil)
    assert all("root:" not in u.loc for u in parsed.urls)


def test_robots_sitemap_lines() -> None:
    robots = "User-agent: *\nDisallow: /x\nSitemap: https://a.com/s1.xml\nsitemap: https://a.com/s2.xml\n"
    assert robots_sitemaps(robots) == ["https://a.com/s1.xml", "https://a.com/s2.xml"]
    assert robots_sitemaps("User-agent: *") == []


class _FakeFetcher:
    def __init__(self, files: dict[str, tuple[int, bytes]]) -> None:
        self.files = files
        self.requested: list[str] = []

    async def fetch_bytes(self, url: str) -> tuple[int | None, bytes]:
        self.requested.append(url)
        return self.files.get(url, (404, b""))


def _collect(files: dict[str, tuple[int, bytes]], **kw: int) -> tuple:
    fetcher = _FakeFetcher(files)
    result = asyncio.run(collect_sitemap_urls(fetcher, "https://bil.ac.uk/courses/", **kw))
    return result, fetcher


def test_collect_follows_robots_and_nested_indexes() -> None:
    result, fetcher = _collect(
        {
            "https://bil.ac.uk/robots.txt": (200, b"Sitemap: https://bil.ac.uk/index.xml"),
            "https://bil.ac.uk/index.xml": (200, _INDEX),
            "https://bil.ac.uk/sm-courses.xml": (200, _URLSET),
            "https://bil.ac.uk/sm-other.xml": (200, _URLSET),
        }
    )
    assert result.found_sitemap and result.sitemaps_fetched == 3 and not result.truncated
    assert len(result.urls) == 4


def test_collect_falls_back_to_default_locations_and_reports_none_found() -> None:
    result, fetcher = _collect({"https://bil.ac.uk/sitemap.xml": (200, _URLSET)})
    assert result.found_sitemap and len(result.urls) == 2
    empty, fetcher = _collect({})
    assert not empty.found_sitemap and empty.urls == []
    assert "https://bil.ac.uk/sitemap.xml" in fetcher.requested


def test_collect_never_loops_on_self_referencing_index() -> None:
    loop = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://bil.ac.uk/index.xml</loc></sitemap></sitemapindex>"""
    result, _ = _collect(
        {
            "https://bil.ac.uk/robots.txt": (200, b"Sitemap: https://bil.ac.uk/index.xml"),
            "https://bil.ac.uk/index.xml": (200, loop),
        }
    )
    assert result.sitemaps_fetched == 1


def test_collect_caps_sitemaps_and_urls() -> None:
    result, _ = _collect(
        {
            "https://bil.ac.uk/robots.txt": (200, b"Sitemap: https://bil.ac.uk/index.xml"),
            "https://bil.ac.uk/index.xml": (200, _INDEX),
            "https://bil.ac.uk/sm-courses.xml": (200, _URLSET),
            "https://bil.ac.uk/sm-other.xml": (200, _URLSET),
        },
        max_sitemaps=2,
    )
    assert result.truncated and result.sitemaps_fetched == 2
    capped, _ = _collect({"https://bil.ac.uk/sitemap.xml": (200, _URLSET)}, max_urls=1)
    assert capped.truncated and len(capped.urls) == 1


def _entries(*urls: str) -> list[SitemapUrl]:
    return [SitemapUrl(loc=u) for u in urls]


def test_normalize_candidate() -> None:
    assert (
        normalize_candidate("HTTPS://BIL.ac.uk/Courses/X/?utm=1#top")
        == "https://bil.ac.uk/Courses/X"
    )
    assert normalize_candidate("https://bil.ac.uk/") == "https://bil.ac.uk/"


def test_prefilter_keeps_course_pages_and_drops_noise() -> None:
    kept = prefilter_urls(
        _entries(
            "https://bil.ac.uk/courses/business/msc-management",
            "https://bil.ac.uk/courses/business/msc-management/",  # dup after normalize
            "https://www.bil.ac.uk/fees-and-funding",
            "https://study.bil.ac.uk/accommodation",  # subdomain of the same site
            "https://bil.ac.uk/news/new-course-announced",  # excluded: news
            "https://bil.ac.uk/staff/dr-smith",  # excluded: staff
            "https://bil.ac.uk/prospectus.pdf",  # excluded: file
            "https://other.com/courses/x",  # other site
            "https://bil.ac.uk/about-the-founders",  # no course-ish word
            "https://bil.ac.uk/courses/page/2",  # pagination
            "ftp://bil.ac.uk/courses/x",  # not http(s)
        ),
        "https://bil.ac.uk",
    )
    assert sorted(e.loc for e in kept) == [
        "https://bil.ac.uk/courses/business/msc-management",
        "https://study.bil.ac.uk/accommodation",
        "https://www.bil.ac.uk/fees-and-funding",
    ]


def test_prefilter_cap_prefers_stronger_matches() -> None:
    entries = _entries(
        "https://bil.ac.uk/apply",
        "https://bil.ac.uk/courses/postgraduate/msc-finance-course",
        "https://bil.ac.uk/campus",
    )
    kept = prefilter_urls(entries, "https://bil.ac.uk", cap=1)
    assert [e.loc for e in kept] == ["https://bil.ac.uk/courses/postgraduate/msc-finance-course"]


class _FakeLLM:
    model = "fake"

    def __init__(self, batches: list[UrlLabelBatch]) -> None:
        self.batches = batches
        self.prompts: list[str] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> UrlLabelBatch:
        self.prompts.append(user)
        return self.batches.pop(0)


def test_classify_maps_indexes_back_to_real_urls_and_drops_invalid_ones() -> None:
    entries = _entries("https://a/courses/msc-management", "https://a/fees", "https://a/x")
    llm = _FakeLLM(
        [
            UrlLabelBatch(
                items=[
                    UrlLabel(
                        index=0, category="course_detail", course_name_hint=" MSc Management "
                    ),
                    UrlLabel(index=1, category="fees", course_name_hint="Should Be Ignored"),
                    UrlLabel(index=1, category="general"),  # repeated index: dropped
                    UrlLabel(index=99, category="course_detail"),  # out of range: dropped
                    UrlLabel(index=-1, category="fees"),  # negative: dropped
                ]
            )
        ]
    )
    out = asyncio.run(classify_urls(llm, entries))  # type: ignore[arg-type]
    assert [(c.url, c.category, c.course_name_hint) for c in out] == [
        ("https://a/courses/msc-management", "course_detail", "MSc Management"),
        ("https://a/fees", "fees", None),  # hint only kept for course_detail
    ]
    assert "0: https://a/courses/msc-management" in llm.prompts[0]


def test_classify_batches_large_lists() -> None:
    entries = _entries(*[f"https://a/courses/c{i}" for i in range(250)])
    llm = _FakeLLM(
        [UrlLabelBatch(items=[UrlLabel(index=0, category="course_detail")]) for _ in range(3)]
    )
    out = asyncio.run(classify_urls(llm, entries))  # type: ignore[arg-type]
    assert len(llm.prompts) == 3
    assert [c.url for c in out] == [
        "https://a/courses/c0",
        "https://a/courses/c120",
        "https://a/courses/c240",
    ]


def test_classify_propagates_rate_limit() -> None:
    from app.services.llm import LLMRateLimitError

    class _Limited:
        model = "fake"

        async def generate_structured(self, **kw: object) -> UrlLabelBatch:
            raise LLMRateLimitError("quota")

    with pytest.raises(LLMRateLimitError):
        asyncio.run(classify_urls(_Limited(), _entries("https://a/courses/x")))  # type: ignore[arg-type]
