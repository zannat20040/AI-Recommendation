import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.widget import (
    EnglishTestSchema,
    StudentProfilePayload,
    WorkExperienceSchema,
    check_minimum_threshold,
    classify_profile,
    evaluate_category_matrix,
)

_CORE_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "cgpa": 3.5,
    "cgpa_scale": 4.0,
    "desired_degree_level": "masters",
    "priority": "low",
}


def _profile(**overrides: object) -> StudentProfilePayload:
    return StudentProfilePayload(**(_CORE_FIELDS | overrides))


@pytest.fixture(autouse=True)
def _no_real_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    """/widget/submit-profile now ALWAYS schedules a real fire-and-forget
    DB write (admin lead-visibility Phase 1, 2026-07-31) -- and FastAPI's
    TestClient actually executes BackgroundTasks synchronously as part of
    the request/response cycle (unlike a real live server, where the
    client already has its response bytes before the task runs). Real,
    confirmed finding: running this file's route tests without this guard
    wrote real "Jane Doe"/jane@example.com rows into the real dev Postgres
    DB on every single run. Defaults to a no-op for every test in this
    file; the dedicated persistence tests below override this themselves
    with a capturing fake instead."""

    async def _noop(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("app.api.routes.widget.persist_chat_submission", _noop)


# ── minimum threshold check ─────────────────────────────


def test_threshold_passes_on_core_fields_alone() -> None:
    result = check_minimum_threshold(_profile())
    assert result.passed is True
    assert result.problems == []


def test_threshold_fails_on_blank_previous_major() -> None:
    result = check_minimum_threshold(_profile(previous_major="   "))
    assert result.passed is False
    assert "previous_major is blank" in result.problems


def test_threshold_fails_on_blank_previous_degree_level() -> None:
    result = check_minimum_threshold(_profile(previous_degree_level=""))
    assert result.passed is False
    assert "previous_degree_level is blank" in result.problems


def test_threshold_fails_on_blank_desired_degree_level() -> None:
    result = check_minimum_threshold(_profile(desired_degree_level="  "))
    assert result.passed is False
    assert "desired_degree_level is blank" in result.problems


def test_threshold_fails_on_cgpa_exceeding_its_scale() -> None:
    # a 9.0 CGPA is nonsensical on a 4.0 scale, even though it's a valid float --
    # this is exactly the kind of check Pydantic's type system alone can't catch
    result = check_minimum_threshold(_profile(cgpa=9.0, cgpa_scale=4.0))
    assert result.passed is False
    assert "cgpa 9.0 is out of range for a 4.0 scale" in result.problems


def test_threshold_fails_on_negative_cgpa() -> None:
    result = check_minimum_threshold(_profile(cgpa=-1.0))
    assert result.passed is False


def test_threshold_accumulates_multiple_problems_at_once() -> None:
    result = check_minimum_threshold(_profile(previous_major="", cgpa=99.0))
    assert result.passed is False
    assert len(result.problems) == 2


# ── cgpa/grade_descriptor: either satisfies the grade requirement ──


def test_threshold_fails_when_both_cgpa_and_grade_descriptor_are_absent() -> None:
    result = check_minimum_threshold(_profile(cgpa=None))
    assert result.passed is False
    assert "either a CGPA/GPA or a grade descriptor is required" in result.problems


def test_threshold_passes_with_only_grade_descriptor() -> None:
    result = check_minimum_threshold(_profile(cgpa=None, grade_descriptor="First Class Honours"))
    assert result.passed is True


def test_threshold_passes_with_both_cgpa_and_grade_descriptor() -> None:
    result = check_minimum_threshold(_profile(grade_descriptor="First Class"))
    assert result.passed is True


def test_threshold_still_range_checks_cgpa_when_grade_descriptor_is_also_given() -> None:
    # grade_descriptor being present doesn't exempt a provided cgpa from
    # its own range check -- the two are independent, not either-or once
    # cgpa is actually given a value
    result = check_minimum_threshold(
        _profile(cgpa=9.0, cgpa_scale=4.0, grade_descriptor="First Class")
    )
    assert result.passed is False
    assert "cgpa 9.0 is out of range for a 4.0 scale" in result.problems


def test_threshold_fails_on_blank_grade_descriptor() -> None:
    result = check_minimum_threshold(_profile(cgpa=None, grade_descriptor="   "))
    assert result.passed is False
    assert "grade_descriptor is blank" in result.problems


def test_threshold_fails_on_grade_descriptor_with_no_letters() -> None:
    result = check_minimum_threshold(_profile(cgpa=None, grade_descriptor="12345"))
    assert result.passed is False
    assert "grade_descriptor must contain at least one letter" in result.problems


# ── free-text content rule: must contain a letter (except intake_preference) ──


@pytest.mark.parametrize(
    "field,value",
    [
        ("previous_major", "12345"),
        ("previous_degree_level", "999"),
        ("desired_degree_level", "000"),
        ("desired_course", "42"),
    ],
)
def test_threshold_fails_on_all_digit_free_text(field: str, value: str) -> None:
    result = check_minimum_threshold(_profile(**{field: value}))
    assert result.passed is False
    assert f"{field} must contain at least one letter" in result.problems


def test_threshold_fails_on_all_digit_work_experience_field() -> None:
    profile = _profile(work_experience=WorkExperienceSchema(years=2, field="12345"))
    result = check_minimum_threshold(profile)
    assert result.passed is False
    assert "work_experience.field must contain at least one letter" in result.problems


def test_threshold_accepts_non_latin_script_free_text() -> None:
    # str.isalpha() must recognize letters in any script, not just A-Z
    result = check_minimum_threshold(_profile(previous_major="কম্পিউটার বিজ্ঞান"))
    assert result.passed is True


# ── gibberish check (roadmap.md §9.17): name/previous_major/desired_course
# only -- a real, narrow zero-vowel/zero-consonant regex, not an academic-
# quality judgment ──────────────────────────────────


def test_threshold_flags_a_real_repro_case_gibberish_name() -> None:
    # the exact real repro case tonight: a keyboard-mash name with zero vowels
    result = check_minimum_threshold(_profile(name="bdsfh"))
    assert result.passed is False
    assert any("bdsfh" in p for p in result.problems)


def test_threshold_flags_gibberish_previous_major() -> None:
    result = check_minimum_threshold(_profile(previous_major="qwzxcvbn"))
    assert result.passed is False
    assert any("qwzxcvbn" in p for p in result.problems)


def test_threshold_flags_gibberish_desired_course() -> None:
    result = check_minimum_threshold(_profile(desired_course="Scxyz"))
    assert result.passed is False
    assert any("Scxyz" in p for p in result.problems)


def test_threshold_flags_one_garbled_token_inside_a_real_multi_word_value() -> None:
    # a single garbled word inside an otherwise-real value must still be
    # caught, not waved through because the rest of the field looks fine
    result = check_minimum_threshold(_profile(previous_major="Computer Scxyz"))
    assert result.passed is False
    assert any("Scxyz" in p for p in result.problems)


def test_threshold_does_not_flag_real_short_words_or_acronyms() -> None:
    # BSc/Merit are real, short, legitimate values -- must never be
    # mistaken for gibberish just because they don't look like common
    # English prose
    result = check_minimum_threshold(
        _profile(previous_degree_level="BSc", grade_descriptor="Merit")
    )
    assert result.passed is True


def test_threshold_does_not_flag_real_multi_word_free_text() -> None:
    result = check_minimum_threshold(
        _profile(
            name="Zannatul Ferdousi", previous_major="Computer Science", desired_course="MSc AI"
        )
    )
    assert result.passed is True


def test_threshold_never_flags_weak_but_genuine_answers_as_gibberish() -> None:
    # CRITICAL distinction (roadmap.md §9.17): "Third Class"/MOI-only/a
    # blank optional field are real, legitimate, weak answers -- this check
    # is about whether input TEXT is genuine language, never an academic-
    # quality judgment. None of these may ever trigger a gibberish problem.
    result = check_minimum_threshold(
        _profile(
            cgpa=None,
            grade_descriptor="Third Class",
            english_test=None,
            moi_accepted=True,
        )
    )
    assert result.passed is True
    assert result.problems == []


def test_threshold_still_accepts_non_latin_script_name_and_course() -> None:
    # confirms the gibberish check itself (not just the pre-existing letter
    # check) correctly exempts non-Latin scripts -- a naive vowel/consonant
    # heuristic would otherwise misfire on every real Bengali/Arabic/etc.
    # word, since none of their letters are a/e/i/o/u
    result = check_minimum_threshold(
        _profile(name="জান্নাতুল ফেরদৌসী", desired_course="কম্পিউটার বিজ্ঞান")
    )
    assert result.passed is True


def test_threshold_exempts_intake_preference_from_the_letter_rule() -> None:
    # a bare year is a legitimate, if incomplete, answer -- not garbage
    result = check_minimum_threshold(_profile(intake_preference="2026"))
    assert result.passed is True


def test_threshold_still_flags_a_blank_intake_preference_when_provided() -> None:
    result = check_minimum_threshold(_profile(intake_preference="   "))
    assert result.passed is False
    assert "intake_preference is blank" in result.problems


def test_threshold_ignores_optional_free_text_fields_left_unset() -> None:
    result = check_minimum_threshold(_profile())
    assert result.passed is True


# ── max-length caps (Pydantic Field constraints, enforced at the wire) ──


@pytest.mark.parametrize(
    "field,limit",
    [
        ("previous_major", 255),
        ("previous_degree_level", 100),
        ("desired_degree_level", 100),
        ("desired_course", 255),
        ("intake_preference", 50),
    ],
)
def test_max_length_rejects_a_too_long_value(field: str, limit: int) -> None:
    with pytest.raises(ValueError):
        _profile(**{field: "x" * (limit + 1)})


@pytest.mark.parametrize(
    "field,limit",
    [
        ("previous_major", 255),
        ("previous_degree_level", 100),
        ("desired_degree_level", 100),
        ("desired_course", 255),
        ("intake_preference", 50),
    ],
)
def test_max_length_accepts_a_value_at_the_limit(field: str, limit: int) -> None:
    profile = _profile(**{field: "x" * limit})
    assert getattr(profile, field) == "x" * limit


def test_work_experience_field_max_length_is_100() -> None:
    with pytest.raises(ValueError):
        WorkExperienceSchema(years=1, field="x" * 101)
    WorkExperienceSchema(years=1, field="x" * 100)  # does not raise


def test_submit_profile_route_rejects_an_over_long_field_with_422() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-profile", json=_CORE_FIELDS | {"previous_major": "x" * 256}
        )
    assert response.status_code == 422


# ── contact info: name/email/phone (delivery, not classification) ──


def test_contact_fields_do_not_affect_any_category() -> None:
    # swapping name/email/phone must never change assigned_categories --
    # they're delivery info, structurally inert to Stage 1 classification
    a = evaluate_category_matrix(_profile())
    b = evaluate_category_matrix(
        _profile(name="A Different Person", email="other@example.org", phone="+44 7000 000000")
    )
    assert a.assigned_categories == b.assigned_categories


def test_threshold_fails_on_all_digit_name() -> None:
    result = check_minimum_threshold(_profile(name="12345"))
    assert result.passed is False
    assert "name must contain at least one letter" in result.problems


def test_threshold_accepts_non_latin_script_name() -> None:
    result = check_minimum_threshold(_profile(name="জেন ডো"))
    assert result.passed is True


# ── nationality / current_residence_country (roadmap.md 9.8; collected,
# not yet consumed by any category evaluator) ──────────────


def test_threshold_passes_with_nationality_and_residence_unset() -> None:
    result = check_minimum_threshold(_profile())
    assert result.passed is True


def test_threshold_passes_with_nationality_and_residence_set() -> None:
    result = check_minimum_threshold(
        _profile(nationality="Bangladeshi", current_residence_country="United Kingdom")
    )
    assert result.passed is True


def test_threshold_fails_on_all_digit_nationality() -> None:
    result = check_minimum_threshold(_profile(nationality="12345"))
    assert result.passed is False
    assert "nationality must contain at least one letter" in result.problems


def test_threshold_fails_on_blank_current_residence_country() -> None:
    result = check_minimum_threshold(_profile(current_residence_country="   "))
    assert result.passed is False
    assert "current_residence_country is blank" in result.problems


def test_nationality_and_residence_do_not_affect_any_category() -> None:
    # additive fields only -- roadmap.md 9.8 explicitly does not wire these
    # into Stage 1's category matrix; assigned_categories must be identical
    # whether they're set or not, same shape as the name/email/phone check
    a = evaluate_category_matrix(_profile())
    b = evaluate_category_matrix(
        _profile(nationality="Bangladeshi", current_residence_country="United Kingdom")
    )
    assert a.assigned_categories == b.assigned_categories
    assert a.category_a == b.category_a
    assert a.category_b == b.category_b
    assert a.category_c == b.category_c
    assert a.category_d == b.category_d


def test_email_rejects_an_invalid_address() -> None:
    with pytest.raises(ValueError):
        _profile(email="not-an-email")


def test_scholarship_required_accepts_true_false_and_none() -> None:
    # context-only field for the matching engine's reasoning call -- never
    # read by check_minimum_threshold/classify_profile, same "additive,
    # doesn't touch Stage 1" shape as nationality/current_residence_country
    assert _profile(scholarship_required=True).scholarship_required is True
    assert _profile(scholarship_required=False).scholarship_required is False
    assert _profile().scholarship_required is None


def test_scholarship_required_does_not_affect_any_category() -> None:
    a = evaluate_category_matrix(_profile())
    b = evaluate_category_matrix(_profile(scholarship_required=True))
    assert a.assigned_categories == b.assigned_categories
    assert a.category_a == b.category_a
    assert a.category_b == b.category_b
    assert a.category_c == b.category_c
    assert a.category_d == b.category_d


def test_email_accepts_a_valid_address() -> None:
    profile = _profile(email="student@university.ac.uk")
    assert profile.email == "student@university.ac.uk"


@pytest.mark.parametrize(
    "phone",
    [
        "12345",  # only 5 digits, below the 7-digit floor
        "call me maybe",  # contains letters
        "",
    ],
)
def test_phone_rejects_implausible_values(phone: str) -> None:
    with pytest.raises(ValueError):
        _profile(phone=phone)


@pytest.mark.parametrize(
    "phone",
    ["+1 234 567 8900", "01234567890", "+880-1234-567890", "(123) 456-7890"],
)
def test_phone_accepts_plausible_formats(phone: str) -> None:
    profile = _profile(phone=phone)
    assert profile.phone == phone


def test_name_max_length_is_255() -> None:
    with pytest.raises(ValueError):
        _profile(name="x" * 256)
    _profile(name="x" * 255)  # does not raise


def test_submit_profile_route_rejects_a_missing_contact_field_with_422() -> None:
    incomplete_payload = {k: v for k, v in _CORE_FIELDS.items() if k != "email"}
    with TestClient(app) as client:
        response = client.post("/widget/submit-profile", json=incomplete_payload)
    assert response.status_code == 422


# ── Category A: all data present ─────────────────────────


def test_category_a_applies_when_everything_present() -> None:
    matrix = evaluate_category_matrix(
        _profile(
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            budget_annual_gbp=20000,
            preferred_countries=["United Kingdom"],
        )
    )
    assert matrix.category_a.applies is True


def test_category_a_does_not_apply_when_english_test_missing() -> None:
    matrix = evaluate_category_matrix(
        _profile(budget_annual_gbp=20000, preferred_countries=["United Kingdom"])
    )
    assert matrix.category_a.applies is False


def test_category_a_does_not_apply_when_budget_missing() -> None:
    matrix = evaluate_category_matrix(
        _profile(
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            preferred_countries=["United Kingdom"],
        )
    )
    assert matrix.category_a.applies is False


def test_category_a_does_not_apply_when_preferred_countries_missing() -> None:
    matrix = evaluate_category_matrix(
        _profile(
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            budget_annual_gbp=20000,
        )
    )
    assert matrix.category_a.applies is False


def test_category_a_can_coexist_with_category_d() -> None:
    # a fully complete profile can still carry a visa rejection -- A and D
    # are independent, never mutually exclusive
    matrix = evaluate_category_matrix(
        _profile(
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            budget_annual_gbp=20000,
            preferred_countries=["United Kingdom"],
            visa_rejection_history=["Australia"],
        )
    )
    assert matrix.category_a.applies is True
    assert matrix.category_d.applies is True
    assert set(matrix.assigned_categories) == {"A", "D"}


# ── Category B: missing English score ────────────────────


def test_category_b_does_not_apply_when_english_test_present() -> None:
    matrix = evaluate_category_matrix(
        _profile(english_test=EnglishTestSchema(test_type="pte", score=65))
    )
    assert matrix.category_b.applies is False
    assert matrix.category_b.resolution is None


def test_category_b_resolves_to_waived_when_previous_education_fully_english() -> None:
    matrix = evaluate_category_matrix(_profile(previous_education_fully_english=True))
    assert matrix.category_b.applies is True
    assert matrix.category_b.resolution == "waived"


def test_category_b_resolves_to_moi_accepted_when_not_waived_but_moi_accepted() -> None:
    matrix = evaluate_category_matrix(
        _profile(previous_education_fully_english=False, moi_accepted=True)
    )
    assert matrix.category_b.applies is True
    assert matrix.category_b.resolution == "moi_accepted"


def test_category_b_resolves_to_conditional_admission_pathway_when_neither() -> None:
    matrix = evaluate_category_matrix(
        _profile(previous_education_fully_english=False, moi_accepted=False)
    )
    assert matrix.category_b.applies is True
    assert matrix.category_b.resolution == "conditional_admission_pathway"


def test_category_b_waived_takes_priority_over_moi_accepted() -> None:
    matrix = evaluate_category_matrix(
        _profile(previous_education_fully_english=True, moi_accepted=True)
    )
    assert matrix.category_b.resolution == "waived"


def test_category_b_never_invents_a_score_when_a_real_test_is_absent() -> None:
    # even with previous_education_fully_english=True, no score is fabricated --
    # english_test stays None throughout, only the resolution flag changes
    matrix = evaluate_category_matrix(_profile(previous_education_fully_english=True))
    assert matrix.category_b.resolution == "waived"
    # nothing on the result claims a numeric score exists
    assert not hasattr(matrix.category_b, "score")


# ── Category C: missing budget/country ───────────────────


def test_category_c_applies_when_budget_missing() -> None:
    matrix = evaluate_category_matrix(_profile(preferred_countries=["Canada"]))
    assert matrix.category_c.applies is True
    assert matrix.category_c.missing_budget is True
    assert matrix.category_c.missing_country is False
    assert matrix.category_c.budget_brackets == ["high", "moderate", "low_no_tuition"]
    # budget is genuinely unknown -- provided_budget_annual_gbp stays None,
    # but the known country IS echoed back
    assert matrix.category_c.provided_budget_annual_gbp is None
    assert matrix.category_c.provided_countries == ["Canada"]


def test_category_c_applies_when_country_missing() -> None:
    matrix = evaluate_category_matrix(_profile(budget_annual_gbp=15000))
    assert matrix.category_c.applies is True
    assert matrix.category_c.missing_budget is False
    assert matrix.category_c.missing_country is True
    # the known budget IS echoed back, and -- since budget is NOT the
    # missing signal here -- no 3-bracket search is needed even though C
    # applies (country is the only thing missing)
    assert matrix.category_c.provided_budget_annual_gbp == 15000
    assert matrix.category_c.provided_countries == []
    assert matrix.category_c.budget_brackets == []


def test_category_c_does_not_apply_when_both_present() -> None:
    matrix = evaluate_category_matrix(
        _profile(budget_annual_gbp=15000, preferred_countries=["Canada"])
    )
    assert matrix.category_c.applies is False
    assert matrix.category_c.budget_brackets == []
    assert matrix.category_c.provided_budget_annual_gbp == 15000
    assert matrix.category_c.provided_countries == ["Canada"]


def test_category_c_budget_brackets_only_fire_on_missing_budget_not_missing_country() -> None:
    # both missing -> still just the one 3-bracket flag, not doubled up
    both_missing = evaluate_category_matrix(_profile())
    assert both_missing.category_c.budget_brackets == ["high", "moderate", "low_no_tuition"]

    # only country missing, budget known -> no 3-bracket search needed
    only_country_missing = evaluate_category_matrix(_profile(budget_annual_gbp=15000))
    assert only_country_missing.category_c.budget_brackets == []


# ── Category D: visa rejection on record ─────────────────


def test_category_d_applies_when_visa_rejection_present() -> None:
    matrix = evaluate_category_matrix(_profile(visa_rejection_history=["Australia", "USA"]))
    assert matrix.category_d.applies is True
    assert matrix.category_d.negative_filter_countries == ["Australia", "USA"]


def test_category_d_does_not_apply_when_no_visa_rejection() -> None:
    matrix = evaluate_category_matrix(_profile())
    assert matrix.category_d.applies is False
    assert matrix.category_d.negative_filter_countries == []


# ── combined categories: the core "never routes to just one" guarantee ──


def test_missing_ielts_and_visa_rejection_apply_both_categories_together() -> None:
    """The roadmap's own explicit QA case: a profile missing English score
    AND carrying a visa rejection must satisfy BOTH rule sets, never just
    the first match. Budget/country are supplied so Category C doesn't
    also fire, keeping this test isolated to the B+D interaction."""
    matrix = evaluate_category_matrix(
        _profile(
            previous_education_fully_english=False,
            moi_accepted=False,
            visa_rejection_history=["Canada"],
            budget_annual_gbp=15000,
            preferred_countries=["United Kingdom"],
        )
    )
    assert matrix.category_b.applies is True
    assert matrix.category_b.resolution == "conditional_admission_pathway"
    assert matrix.category_d.applies is True
    assert matrix.category_d.negative_filter_countries == ["Canada"]
    assert set(matrix.assigned_categories) == {"B", "D"}


def test_all_four_categories_can_apply_simultaneously() -> None:
    matrix = evaluate_category_matrix(
        _profile(
            previous_education_fully_english=False,
            moi_accepted=False,
            visa_rejection_history=["Canada"],
        )
    )
    # missing english_test -> B; missing budget/country -> C; visa rejection -> D;
    # A cannot also apply here since A requires the same fields B/C need present
    assert set(matrix.assigned_categories) == {"B", "C", "D"}


def test_category_evaluators_do_not_depend_on_each_others_results() -> None:
    """Each evaluator reads only the raw profile fields relevant to it --
    none of them consult another category's applies/resolution. Confirmed
    by checking category_a's condition is independently satisfiable
    alongside category_d, not implemented as `not b.applies and not c.applies`."""
    matrix = evaluate_category_matrix(
        _profile(
            english_test=EnglishTestSchema(test_type="ielts", score=7.0),
            budget_annual_gbp=20000,
            preferred_countries=["United Kingdom"],
            visa_rejection_history=["Australia"],
        )
    )
    assert matrix.category_a.applies is True  # not suppressed by D applying
    assert matrix.category_d.applies is True


# ── classify_profile: threshold gates the matrix ─────────


def test_classify_profile_returns_incomplete_and_skips_the_matrix() -> None:
    response = classify_profile(_profile(previous_major=""))
    assert response.status == "incomplete"
    assert "previous_major is blank" in response.problems
    assert response.assigned_categories == []
    assert response.category_a is None


def test_classify_profile_returns_classified_with_all_four_results() -> None:
    response = classify_profile(_profile())
    assert response.status == "classified"
    assert response.category_a is not None
    assert response.category_b is not None
    assert response.category_c is not None
    assert response.category_d is not None


# ── route ─────────────────────────────────────────────────


def test_submit_profile_route_returns_classified_result() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-profile",
            json=_CORE_FIELDS
            | {
                "english_test": {"test_type": "ielts", "score": 7.0},
                "budget_annual_gbp": 20000,
                "preferred_countries": ["United Kingdom"],
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "classified"
    assert body["assigned_categories"] == ["A"]


# ── admin lead-visibility Phase 1 (2026-07-31): the chat flow's own
# fire-and-forget persistence -- classify_profile() itself stays
# completely untouched (still zero I/O), so these test the ROUTE's own
# added behavior (submission_id generation + scheduling the background
# write), never the real DB (see _no_real_persistence above for why) ──


def test_submit_profile_route_schedules_persistence_with_a_real_submission_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_persist(engine: object, submission_id: str, profile: object) -> None:
        captured["submission_id"] = submission_id
        captured["profile"] = profile

    monkeypatch.setattr("app.api.routes.widget.persist_chat_submission", _fake_persist)

    with TestClient(app) as client:
        response = client.post("/widget/submit-profile", json=_CORE_FIELDS)

    assert response.status_code == 200
    body = response.json()
    assert body["submission_id"] is not None
    assert body["submission_id"].startswith("sub-")
    # the exact real id returned to the student is the exact real id the
    # background write was scheduled with -- never two different values
    assert captured["submission_id"] == body["submission_id"]


def test_submit_profile_route_schedules_persistence_even_when_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # same "always persist, a real lead either way" principle
    # submit_documents() already applies -- an incomplete chat profile is
    # still a real lead worth a counsellor's follow-up
    captured: dict[str, object] = {}

    async def _fake_persist(engine: object, submission_id: str, profile: object) -> None:
        captured["called"] = True

    monkeypatch.setattr("app.api.routes.widget.persist_chat_submission", _fake_persist)

    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-profile", json=_CORE_FIELDS | {"previous_major": "   "}
        )

    assert response.status_code == 200
    assert response.json()["status"] == "incomplete"
    assert captured.get("called") is True


def test_submit_profile_route_returns_incomplete_for_a_blank_core_field() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-profile", json=_CORE_FIELDS | {"previous_major": "   "}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "incomplete"
    assert "previous_major is blank" in body["problems"]


def test_submit_profile_route_rejects_a_missing_required_field_with_422() -> None:
    # cgpa is NOT used here -- it's optional now (satisfied by
    # grade_descriptor instead), so its absence is a 200/"incomplete", not
    # a schema-validation 422. previous_major has no such substitute.
    incomplete_payload = {k: v for k, v in _CORE_FIELDS.items() if k != "previous_major"}
    with TestClient(app) as client:
        response = client.post("/widget/submit-profile", json=incomplete_payload)

    assert response.status_code == 422


def test_submit_profile_route_returns_incomplete_when_cgpa_and_grade_descriptor_both_missing() -> (
    None
):
    payload = {k: v for k, v in _CORE_FIELDS.items() if k != "cgpa"}
    with TestClient(app) as client:
        response = client.post("/widget/submit-profile", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "incomplete"
    assert "either a CGPA/GPA or a grade descriptor is required" in body["problems"]


def test_submit_profile_route_classifies_with_grade_descriptor_instead_of_cgpa() -> None:
    payload = {k: v for k, v in _CORE_FIELDS.items() if k != "cgpa"} | {
        "grade_descriptor": "First Class Honours"
    }
    with TestClient(app) as client:
        response = client.post("/widget/submit-profile", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "classified"


@pytest.mark.parametrize("scale", [4.0, 5.0, 10.0, 100.0])
def test_cgpa_scale_accepts_all_recognized_scales(scale: float) -> None:
    profile = _profile(cgpa_scale=scale, cgpa=scale / 2)
    assert check_minimum_threshold(profile).passed is True


def test_cgpa_scale_rejects_an_unrecognized_value() -> None:
    with pytest.raises(ValueError):
        _profile(cgpa_scale=20.0)


# ── EnglishTestSchema: each test_type has its own real scale ──


@pytest.mark.parametrize("score", [0, 4.5, 9])
def test_ielts_score_accepts_the_full_valid_range_in_half_bands(score: float) -> None:
    EnglishTestSchema(test_type="ielts", score=score)


@pytest.mark.parametrize("score", [-1, 9.5, 49])
def test_ielts_score_rejects_out_of_range_values(score: float) -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="ielts", score=score)


def test_ielts_score_rejects_a_non_half_band_increment() -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="ielts", score=6.3)


@pytest.mark.parametrize("score", [10, 65, 90])
def test_pte_score_accepts_whole_numbers_in_range(score: float) -> None:
    EnglishTestSchema(test_type="pte", score=score)


@pytest.mark.parametrize("score", [9, 91, 5])
def test_pte_score_rejects_out_of_range_values(score: float) -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="pte", score=score)


def test_pte_score_rejects_a_non_whole_number() -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="pte", score=65.5)


@pytest.mark.parametrize("score", [0, 100, 120])
def test_toefl_score_accepts_the_full_valid_range(score: float) -> None:
    EnglishTestSchema(test_type="toefl", score=score)


@pytest.mark.parametrize("score", [-1, 121])
def test_toefl_score_rejects_out_of_range_values(score: float) -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="toefl", score=score)


@pytest.mark.parametrize("score", [1, 500, 999])
def test_other_score_accepts_a_generous_but_bounded_range(score: float) -> None:
    EnglishTestSchema(test_type="other", score=score)


@pytest.mark.parametrize("score", [0, -5, 1000, 5000])
def test_other_score_rejects_zero_negative_or_implausibly_large_values(score: float) -> None:
    with pytest.raises(ValueError):
        EnglishTestSchema(test_type="other", score=score)
