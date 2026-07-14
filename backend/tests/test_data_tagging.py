import pytest

from app.services.data_tagging import suggest_data_type


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://x.ac.uk/study/tuition-fees", "tuition_fees"),
        ("https://x.ac.uk/fees/", "tuition_fees"),
        ("https://x.ac.uk/undergraduate/costs", "tuition_fees"),
        ("https://x.ac.uk/admissions", "admission_criteria"),
        ("https://x.ac.uk/how-to-apply", "admission_criteria"),
        ("https://x.ac.uk/entry-requirements", "admission_criteria"),
        ("https://x.ac.uk/accommodation/halls", "accommodation"),
        ("https://x.ac.uk/student-housing", "accommodation"),
        ("https://x.ac.uk/about/history", None),
    ],
)
def test_suggest_data_type(url: str, expected: str | None) -> None:
    assert suggest_data_type(url) == expected


def test_word_boundaries_prevent_substring_false_positives() -> None:
    assert suggest_data_type("https://x.ac.uk/campus-coffees") is None


def test_query_params_cannot_influence_the_tag() -> None:
    assert suggest_data_type("https://x.ac.uk/about?ref=fees") is None
