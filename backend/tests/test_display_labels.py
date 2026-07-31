from app.services.display_labels import (
    candidate_confidence_label,
    path_label,
    review_status_label,
)


def test_path_label_alumni_precedent() -> None:
    assert path_label("alumni_precedent") == "Based on a similar student's outcome"


def test_path_label_university_fallback() -> None:
    assert (
        path_label("university_fallback")
        == "Based on matching the student's profile against university data"
    )


def test_path_label_no_match() -> None:
    assert path_label("no_match") == "No strong match was found"


def test_path_label_falls_back_to_raw_value_for_an_unrecognized_path() -> None:
    # never raises, never blanks a real value -- just passes through
    # whatever it doesn't recognize (e.g. a future new path)
    assert path_label("something_new") == "something_new"


def test_review_status_label_approved() -> None:
    assert review_status_label("approved") == "Approved"


def test_review_status_label_flagged() -> None:
    assert review_status_label("flagged") == "Flagged"


def test_review_status_label_none_is_unreviewed() -> None:
    assert review_status_label(None) == "Unreviewed"


def test_candidate_confidence_label_true_is_strong_match() -> None:
    # deliberately "Strong match," not "Confirmed match" -- never implies a guarantee
    assert candidate_confidence_label(True) == "Strong match"


def test_candidate_confidence_label_false_reuses_the_exact_student_facing_phrase() -> None:
    # verbatim match to widget/src/MatchResults.tsx's CandidateCard wording
    assert candidate_confidence_label(False) == "Other option to consider"
