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


def test_bundle_tie_with_genuinely_different_cgpa_blocks() -> None:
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


def test_bundle_tie_with_genuinely_different_major_blocks() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "cv.pdf",
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=3.5,
            ),
            _doc(
                "upl-2",
                "certificate.pdf",
                alumni_previous_major="Electrical Engineering",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=3.5,
            ),
        ]
    )

    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is True


def test_bundle_tie_with_identical_major_and_no_cgpa_in_either_does_not_block() -> None:
    """A CV and an SOP both stating the exact same bachelors degree, with
    neither stating a CGPA, is agreement, not disagreement -- a real case
    caught from actual production data (two docs: 'Software Engineering',
    'bachelors', both CGPA null)."""
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "cv.docx",
                alumni_previous_major="Software Engineering",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=None,
            ),
            _doc(
                "upl-2",
                "sop.docx",
                alumni_previous_major="Software Engineering",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=None,
            ),
        ]
    )

    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False
    assert result.profile.alumni_previous_major == "Software Engineering"
    assert result.profile.alumni_previous_degree_level == "bachelors"
    assert result.profile.alumni_cgpa is None  # neither document stated one -- not a conflict


def test_bundle_tie_with_same_major_where_only_one_states_cgpa_combines() -> None:
    """A field only one tied document stated isn't a disagreement -- combine
    instead of discarding the value the other document already agrees with."""
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "cv.docx",
                alumni_previous_major="Software Engineering",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=None,
            ),
            _doc(
                "upl-2",
                "transcript.docx",
                alumni_previous_major="Software Engineering",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=3.4,
            ),
        ]
    )

    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False
    assert result.profile.alumni_cgpa == 3.4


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


# ── free-text degree levels: known-levels table, unknowns never auto-block ──


def test_bundle_ranks_a_known_free_text_level_other_than_the_three_originals() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "diploma.pdf",
                alumni_previous_major="Business",
                alumni_previous_degree_level="Diploma",
                alumni_cgpa=3.0,
            ),
            _doc(
                "upl-2",
                "bsc.pdf",
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="Bachelors",
                alumni_cgpa=3.5,
            ),
        ]
    )

    assert result.profile.alumni_previous_major == "Computer Science"
    assert result.profile.alumni_previous_degree_level == "Bachelors"


def test_bundle_level_matching_is_case_and_whitespace_insensitive() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "cert.pdf",
                alumni_previous_major="Business",
                alumni_previous_degree_level="  PhD  ",
                alumni_cgpa=3.0,
            ),
        ]
    )

    assert result.profile.alumni_previous_degree_level == "  PhD  "  # original text preserved
    assert result.bundle_conflict is None  # single candidate, nothing to report


def test_bundle_unrecognized_level_never_wins_over_a_recognized_one() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "pgcert.pdf",
                alumni_previous_major="Postgrad Cert Holder",
                alumni_previous_degree_level="Postgraduate Certificate in Management",
                alumni_cgpa=3.9,
            ),
            _doc(
                "upl-2",
                "bsc.pdf",
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="Bachelors",
                alumni_cgpa=3.2,
            ),
        ]
    )

    # the unrecognized free-text level ("Postgraduate Certificate in
    # Management" isn't an exact known-table match) never wins the ranking,
    # even though it's arguably a higher real-world level than a bachelors
    assert result.profile.alumni_previous_major == "Computer Science"
    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False


def test_bundle_two_unrecognized_levels_never_force_a_blocking_tie() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "a.pdf",
                alumni_previous_major="Business Admin",
                alumni_previous_degree_level="Associate of Arts",
                alumni_cgpa=3.0,
            ),
            _doc(
                "upl-2",
                "b.pdf",
                alumni_previous_major="Marketing",
                alumni_previous_degree_level="Associate of Arts",
                alumni_cgpa=3.4,
            ),
        ]
    )

    # same unrecognized level text on both documents -- still never blocks;
    # falls back to first non-null major (informational only)
    assert result.bundle_conflict is not None
    assert result.bundle_conflict.blocking is False
    assert result.profile.alumni_previous_major == "Business Admin"


def test_bundle_recognized_diploma_ranks_below_bachelors() -> None:
    result = merge_documents(
        [
            _doc(
                "upl-1",
                "bsc.pdf",
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="bachelors",
                alumni_cgpa=3.5,
            ),
            _doc(
                "upl-2",
                "diploma.pdf",
                alumni_previous_major="IT Support",
                alumni_previous_degree_level="diploma",
                alumni_cgpa=3.0,
            ),
        ]
    )

    assert result.profile.alumni_previous_major == "Computer Science"
