"""combine(): the deterministic rule the admin chose -- lowest non-zero number,
True if any intake says True."""

from app.services.requirements_rollup import combine, intake_text, merge_with_current


def test_numbers_take_the_lowest_and_ignore_zero_and_missing() -> None:
    out = combine(
        [
            {"min_ielts_required": 6.5, "average_tuition_fee_annual_gbp": 9900},
            {"min_ielts_required": 6.0, "average_tuition_fee_annual_gbp": 0},
            {"min_pte_required": 0},
            {},
        ]
    )
    assert out == {"min_ielts_required": 6.0, "average_tuition_fee_annual_gbp": 9900}


def test_booleans_are_true_if_any_and_false_is_never_proposed() -> None:
    out = combine([{"moi_allowed": False, "scholarship_available": True}, {"moi_allowed": False}])
    assert out == {"scholarship_available": True}


def test_nothing_stated_proposes_nothing() -> None:
    assert combine([{}, {"min_ielts_required": 0}]) == {}


def test_intake_text_includes_scholarship_state() -> None:
    assert "none available" in intake_text({"no_scholarship": True})
    assert intake_text({}) == ""


def test_merge_only_lowers_numbers_and_only_sets_booleans_to_true() -> None:
    current = {"min_ielts_required": 6.5, "min_pte_required": None, "moi_allowed": False}
    found = {"min_ielts_required": 6.0, "min_pte_required": 55, "moi_allowed": True}
    delta = merge_with_current(current, found)
    assert delta["min_ielts_required"]["proposed"] == 6.0  # lower wins
    assert delta["min_pte_required"]["proposed"] == 55  # empty gets filled
    assert delta["moi_allowed"]["proposed"] is True
    # a higher number or an already-true flag changes nothing
    assert (
        merge_with_current(
            {"min_ielts_required": 6.0, "moi_allowed": True},
            {"min_ielts_required": 6.5, "moi_allowed": True},
        )
        == {}
    )
