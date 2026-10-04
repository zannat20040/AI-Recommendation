"""Unit tests for the pipeline agent's mapping-fallback fuzzy scoring."""

from app.services.university_fuzzy_match import (
    AUTO_MAP_MIN_CONFIDENCE,
    best_fuzzy_match,
    is_high_confidence,
)

_CANDIDATES = [
    ("uni-brunel", "Brunel University London"),
    ("uni-greenwich", "University of Greenwich"),
    ("uni-strathclyde", "University of Strathclyde"),
]


def test_exact_match_scores_100() -> None:
    master_id, name, score = best_fuzzy_match("Brunel University London", _CANDIDATES)
    assert master_id == "uni-brunel"
    assert name == "Brunel University London"
    assert score == 100.0
    assert is_high_confidence(score)


def test_close_variant_is_high_confidence() -> None:
    # Word-order/extra-token difference, same real words -- token_set_ratio
    # tolerates this, a plain substring/equality check would not.
    master_id, _, score = best_fuzzy_match("Greenwich University", _CANDIDATES)
    assert master_id == "uni-greenwich"
    assert is_high_confidence(score)


def test_unrelated_name_is_not_high_confidence() -> None:
    master_id, _, score = best_fuzzy_match("Totally Different College", _CANDIDATES)
    # best_fuzzy_match always returns SOME best-scoring candidate even when
    # none are a real match -- is_high_confidence is what the caller must
    # check before trusting it enough to auto-map.
    assert master_id is not None
    assert not is_high_confidence(score)


def test_empty_candidates_returns_none_and_zero_score() -> None:
    master_id, name, score = best_fuzzy_match("Any University", [])
    assert master_id is None
    assert name is None
    assert score == 0.0
    assert not is_high_confidence(score)


def test_boundary_score_is_high_confidence() -> None:
    assert is_high_confidence(AUTO_MAP_MIN_CONFIDENCE)
    assert not is_high_confidence(AUTO_MAP_MIN_CONFIDENCE - 0.1)
