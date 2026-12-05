"""combine(): the deterministic rule the admin chose -- lowest non-zero number,
True if any intake says True."""

from app.services.requirements_rollup import combine, intake_text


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
