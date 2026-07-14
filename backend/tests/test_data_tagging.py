import pytest

from app.services.data_tagging import suggest_data_type


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://x.ac.uk/study/tuition-fees", "tuition_fees"),
        ("https://x.ac.uk/fees/", "tuition_fees"),
        ("https://x.ac.uk/undergraduate/costs", "tuition_fees"),
        ("https://x.ac.uk/admissions", "admission_criteria"),
        ("https://x.ac.uk/entry-requirements", "admission_criteria"),
        ("https://x.ac.uk/undergraduate/entry-criteria", "admission_criteria"),
        ("https://x.ac.uk/international/ielts-scores", "admission_criteria"),
        ("https://x.ac.uk/accommodation/halls", "accommodation"),
        ("https://x.ac.uk/student-housing", "accommodation"),
        ("https://x.ac.uk/about/history", None),
        # "apply" alone is not an admission_criteria trigger (it caused false
        # positives like accommodation/how-to-apply); application pages stay
        # untagged unless another rule matches
        ("https://x.ac.uk/how-to-apply", None),
        ("https://x.ac.uk/apply-online", None),
    ],
)
def test_suggest_data_type(url: str, expected: str | None) -> None:
    assert suggest_data_type(url) == expected


def test_specific_categories_win_over_admission_criteria() -> None:
    # both rules match, but the more specific category is checked first
    assert suggest_data_type("https://x.ac.uk/admissions/accommodation") == "accommodation"
    assert suggest_data_type("https://x.ac.uk/admission/fees") == "tuition_fees"


def test_accommodation_application_pages_tag_as_accommodation() -> None:
    # the regression that prompted removing "apply": this page is about
    # accommodation, not admission criteria
    assert (
        suggest_data_type("https://www.brunel.ac.uk/life/accommodation/how-to-apply")
        == "accommodation"
    )


def test_word_boundaries_prevent_substring_false_positives() -> None:
    assert suggest_data_type("https://x.ac.uk/campus-coffees") is None


def test_query_params_cannot_influence_the_tag() -> None:
    assert suggest_data_type("https://x.ac.uk/about?ref=fees") is None
