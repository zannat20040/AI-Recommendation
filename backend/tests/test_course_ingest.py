"""merge_scraped_data: null never overwrites, manual edits are locked."""

from datetime import datetime

from app.services.course_extraction import VerifiedCourse
from app.services.course_ingest import _same_page_course, merge_scraped_data
from app.services.courses import Course, IntakeData, IntakeScholarship


def test_scraped_value_fills_an_empty_field() -> None:
    result = merge_scraped_data(IntakeData(), {}, IntakeData(fees="GBP 12,000"))
    assert result.data.fees == "GBP 12,000" and result.changed == ["fees"]


def test_null_never_overwrites_an_existing_value() -> None:
    current = IntakeData(fees="GBP 12,000", key_dates="Applications close 8 January 2027.")
    result = merge_scraped_data(current, {}, IntakeData())  # page said nothing
    assert result.data == current and result.changed == [] and result.locked_skipped == []


def test_empty_string_and_empty_list_count_as_nothing() -> None:
    current = IntakeData(required_documents=["Passport"], fees="x")
    result = merge_scraped_data(current, {}, IntakeData(required_documents=[], fees=""))
    assert result.data == current and result.changed == []


def test_unlocked_field_is_overwritten_by_a_newer_scrape() -> None:
    prov = {"fees": {"source": "scrape", "locked": False}}
    result = merge_scraped_data(IntakeData(fees="old"), prov, IntakeData(fees="new"))
    assert result.data.fees == "new" and result.changed == ["fees"]


def test_manually_edited_field_is_locked_and_the_disagreement_is_reported() -> None:
    prov = {"fees": {"source": "manual", "locked": True}}
    current = IntakeData(fees="hand-corrected", academic_requirement="old")
    proposed = IntakeData(fees="scraped", academic_requirement="new")
    result = merge_scraped_data(current, prov, proposed)
    assert result.data.fees == "hand-corrected"  # untouched
    assert result.data.academic_requirement == "new"  # unlocked field still updates
    assert result.locked_skipped == ["fees"] and result.changed == ["academic_requirement"]


def test_locked_field_with_the_same_value_is_not_a_conflict() -> None:
    prov = {"fees": {"source": "manual", "locked": True}}
    result = merge_scraped_data(IntakeData(fees="same"), prov, IntakeData(fees="same"))
    assert result.changed == [] and result.locked_skipped == []


def test_scrape_can_never_assert_no_scholarship() -> None:
    result = merge_scraped_data(IntakeData(), {}, IntakeData(no_scholarship=True))
    assert result.data.no_scholarship is False and result.changed == []


def test_scholarship_list_is_replaced_only_when_the_page_lists_some() -> None:
    sch = IntakeScholarship(name="Merit", amount="GBP 5,000")
    assert merge_scraped_data(
        IntakeData(), {}, IntakeData(scholarships=[sch])
    ).data.scholarships == [sch]
    current = IntakeData(scholarships=[sch])
    assert merge_scraped_data(current, {}, IntakeData(scholarships=[])).data.scholarships == [sch]


def test_merge_does_not_mutate_its_inputs() -> None:
    current = IntakeData(fees="old")
    merge_scraped_data(current, {}, IntakeData(fees="new"))
    assert current.fees == "old"


def _course(name: str, degree: str = "Postgraduate") -> Course:
    now = datetime(2026, 12, 8)
    return Course(
        id=1,
        master_university_id="u",
        course_name=name,
        degree_level=degree,
        campus="",
        study_mode="",
        duration="",
        ai_created=True,
        needs_review=False,
        created_at=now,
        updated_at=now,
    )


def _found(name: str, degree: str = "Postgraduate - taught") -> VerifiedCourse:
    return VerifiedCourse(
        course_name=name, degree_level=degree, campus="", study_mode="", duration="", intakes=[]
    )


def test_same_page_course_ignores_filler_words_in_the_name() -> None:
    linked = [_course("MSc Occupational Psychology"), _course("MA Applied Linguistics")]
    found = _same_page_course(linked, _found("MSc in Occupational Psychology"), 2)
    assert found is linked[0]


def test_same_page_course_still_keeps_different_courses_apart() -> None:
    linked = [_course("MSc Occupational Psychology"), _course("MA Applied Linguistics")]
    assert _same_page_course(linked, _found("MSc Organisational Psychology"), 2) is None


def test_same_page_course_does_not_join_a_different_degree_level() -> None:
    linked = [
        _course("Occupational Psychology", "Undergraduate"),
        _course("Other", "Undergraduate"),
    ]
    assert _same_page_course(linked, _found("Occupational Psychology"), 2) is None
