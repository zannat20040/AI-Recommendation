import pytest

from app.services.urls import normalize_url
from app.services.whitelist import plan_additions

# Real-world variant pairs: two URLs an admin could plausibly paste for the
# same page (copied from a browser bar, a tracking link, an old bookmark).
# Each pair must collapse to the same normalized form.
REAL_WORLD_VARIANT_PAIRS = [
    pytest.param(
        "http://www.ox.ac.uk/admissions/undergraduate/fees-and-funding/",
        "https://www.ox.ac.uk/admissions/undergraduate/fees-and-funding?utm_source=facebook&utm_medium=social",
        "www.ox.ac.uk/admissions/undergraduate/fees-and-funding",
        id="http-vs-https-with-utm-tracking",
    ),
    pytest.param(
        "https://WWW.UCL.AC.UK/Prospective-Students/Accommodation",
        "https://www.ucl.ac.uk/prospective-students/accommodation/",
        "www.ucl.ac.uk/prospective-students/accommodation",
        id="uppercase-paste-vs-lowercase-with-slash",
    ),
    pytest.param(
        "https://www.manchester.ac.uk:443/study/international/tuition-fees",
        "http://www.manchester.ac.uk/study/international/tuition-fees",
        "www.manchester.ac.uk/study/international/tuition-fees",
        id="explicit-default-port-vs-plain-http",
    ),
    pytest.param(
        "https://www.ed.ac.uk/studying/postgraduate/fees#international",
        "www.ed.ac.uk/studying/postgraduate/fees",
        "www.ed.ac.uk/studying/postgraduate/fees",
        id="anchor-fragment-vs-scheme-less-paste",
    ),
    pytest.param(
        "https://www.bristol.ac.uk/accommodation/?ref=nav&session=abc123",
        "http://www.bristol.ac.uk/accommodation",
        "www.bristol.ac.uk/accommodation",
        id="session-and-nav-params-vs-bare-url",
    ),
    pytest.param(
        "https://warwick.ac.uk/study/undergraduate/apply/",
        "HTTP://warwick.ac.uk/study/undergraduate/apply?gclid=EAIaIQobChMI",
        "warwick.ac.uk/study/undergraduate/apply",
        id="google-ads-click-id-vs-uppercase-scheme",
    ),
]


@pytest.mark.parametrize(("variant_a", "variant_b", "expected"), REAL_WORLD_VARIANT_PAIRS)
def test_real_world_variant_pairs_normalize_identically(
    variant_a: str, variant_b: str, expected: str
) -> None:
    assert normalize_url(variant_a) == normalize_url(variant_b) == expected


@pytest.mark.parametrize(("variant_a", "variant_b", "expected"), REAL_WORLD_VARIANT_PAIRS)
def test_real_world_variant_pairs_yield_one_whitelist_entry(
    variant_a: str, variant_b: str, expected: str
) -> None:
    plan = plan_additions([variant_a, variant_b], existing_normalized=set())

    assert [c.normalized_url for c in plan.to_add] == [expected]
    assert plan.skipped_existing == [variant_b]


def test_protocol_query_and_trailing_slash_variants_are_the_same_link() -> None:
    """The test required by spec: these two must be treated as one link."""
    assert normalize_url("http://x.com/fees/") == normalize_url("https://x.com/fees?ref=nav")
    assert normalize_url("http://x.com/fees/") == "x.com/fees"


def test_whitelist_plan_collapses_variants_to_one_entry() -> None:
    plan = plan_additions(
        ["http://x.com/fees/", "https://x.com/fees?ref=nav"], existing_normalized=set()
    )

    assert [c.normalized_url for c in plan.to_add] == ["x.com/fees"]
    assert plan.skipped_existing == ["https://x.com/fees?ref=nav"]


def test_whitelist_plan_skips_urls_already_in_database() -> None:
    plan = plan_additions(["https://x.com/fees"], existing_normalized={"x.com/fees"})

    assert plan.to_add == []
    assert plan.skipped_existing == ["https://x.com/fees"]


def test_normalize_lowercases_host_and_path() -> None:
    assert normalize_url("https://X.com/Fees") == "x.com/fees"


def test_normalize_strips_fragment_and_default_ports() -> None:
    assert normalize_url("https://x.com:443/fees#section") == "x.com/fees"
    assert normalize_url("http://x.com:80/fees") == "x.com/fees"


def test_normalize_handles_scheme_less_input_and_bare_domain() -> None:
    assert normalize_url("x.com/fees/") == "x.com/fees"
    assert normalize_url("https://x.com/") == "x.com"


def test_normalize_keeps_distinct_pages_distinct() -> None:
    assert normalize_url("https://x.com/fees") != normalize_url("https://x.com/admissions")
