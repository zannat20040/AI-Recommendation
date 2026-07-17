"""Pass-3 merge: N per-document profiles -> ONE profile for a single review."""

from app.services.alumni_extraction import ExtractedAlumniProfile
from app.services.alumni_merge import DocumentProfile, merge_documents


def _doc(upload_id: str, filename: str, **fields: object) -> DocumentProfile:
    return DocumentProfile(
        upload_id=upload_id,
        original_filename=filename,
        profile=ExtractedAlumniProfile(**fields),
    )


def test_optional_scalar_coalesces_to_first_non_null_in_document_order() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_ielts_score=None),
            _doc("upl-2", "transcript.pdf", alumni_ielts_score=6.5),
        ]
    )

    assert result.profile.alumni_ielts_score == 6.5
    assert result.conflicts == []


def test_optional_scalar_no_conflict_when_documents_agree() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_ielts_score=6.5),
            _doc("upl-2", "transcript.pdf", alumni_ielts_score=6.5),
        ]
    )

    assert result.profile.alumni_ielts_score == 6.5
    assert result.conflicts == []


def test_optional_scalar_conflict_reported_but_not_blocking() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_ielts_score=6.5),
            _doc("upl-2", "certificate.pdf", alumni_ielts_score=7.0),
        ]
    )

    assert result.profile.alumni_ielts_score == 6.5  # first-found still wins
    [conflict] = result.conflicts
    assert conflict.field == "alumni_ielts_score"
    assert conflict.blocking is False
    assert conflict.chosen_value == 6.5
    assert {opt.value for opt in conflict.options} == {6.5, 7.0}


def test_false_counts_as_a_stated_value_not_missing() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_moi_accepted=False),
            _doc("upl-2", "transcript.pdf", alumni_moi_accepted=None),
        ]
    )

    assert result.profile.alumni_moi_accepted is False
    assert result.conflicts == []


def test_false_vs_true_is_a_conflict() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_moi_accepted=False),
            _doc("upl-2", "letter.pdf", alumni_moi_accepted=True),
        ]
    )

    [conflict] = result.conflicts
    assert conflict.field == "alumni_moi_accepted"
    assert conflict.chosen_value is False


def test_required_scalar_conflict_withholds_the_value() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_tuition_budget_paid=13000),
            _doc("upl-2", "receipt.pdf", alumni_tuition_budget_paid=15000),
        ]
    )

    assert result.profile.alumni_tuition_budget_paid is None
    [conflict] = result.conflicts
    assert conflict.field == "alumni_tuition_budget_paid"
    assert conflict.blocking is True
    assert conflict.chosen_value is None


def test_required_scalar_no_conflict_still_coalesces() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_tuition_budget_paid=None),
            _doc("upl-2", "receipt.pdf", alumni_tuition_budget_paid=13000),
        ]
    )

    assert result.profile.alumni_tuition_budget_paid == 13000
    assert result.conflicts == []


def test_bundle_picks_the_highest_ranked_degree_level_document() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "bsc_transcript.pdf",
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=3.6,
            ),
            _doc(
                "upl-2",
                "msc_certificate.pdf",
                alumni_previous_major="Data Science",
                alumni_previous_degree_level="masters",
                alumni_cgpa=3.8,
            ),
        ]
    )

    assert result.profile.alumni_previous_major == "Data Science"
    assert result.profile.alumni_previous_degree_level == "masters"
    assert result.profile.alumni_cgpa == 3.8
    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False


def test_bundle_tie_at_the_same_rank_withholds_all_three_fields() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "msc_transcript.pdf",
                alumni_previous_major="Data Science",
                alumni_previous_degree_level="masters",
                alumni_cgpa=3.8,
            ),
            _doc(
                "upl-2",
                "msc_certificate.pdf",
                alumni_previous_major="Data Science",
                alumni_previous_degree_level="masters",
                alumni_cgpa=3.75,
            ),
        ]
    )

    assert result.profile.alumni_previous_major is None
    assert result.profile.alumni_previous_degree_level is None
    assert result.profile.alumni_cgpa is None
    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is True
    assert len(result.bundle_conflict.candidates) == 2


def test_bundle_falls_back_to_first_non_null_major_when_no_level_stated() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "sop.pdf", alumni_previous_major=None, alumni_cgpa=3.2),
            _doc("upl-2", "cv.pdf", alumni_previous_major="Physics", alumni_cgpa=None),
        ]
    )

    # fallback anchors on major presence, not completeness -- documented tradeoff
    assert result.profile.alumni_previous_major == "Physics"
    assert result.profile.alumni_cgpa is None
    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False


def test_list_fields_union_dedupe_case_insensitive_first_seen_casing() -> None:
    result = merge_documents(
        [
            _doc("upl-1", "cv.pdf", alumni_original_pref_countries=["UK", "Canada"]),
            _doc("upl-2", "sop.pdf", alumni_original_pref_countries=["uk", "Australia"]),
        ]
    )

    assert result.profile.alumni_original_pref_countries == ["UK", "Canada", "Australia"]


def test_merge_with_no_documents_returns_blank_profile_and_no_conflicts() -> None:
    result = merge_documents([])

    assert result.profile == ExtractedAlumniProfile()
    assert result.conflicts == []
    assert result.bundle_conflict is None
