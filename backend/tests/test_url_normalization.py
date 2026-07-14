from app.services.urls import normalize_url
from app.services.whitelist import plan_additions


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
