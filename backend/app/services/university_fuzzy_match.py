"""Fuzzy university-name matching for the autonomous pipeline agent's
CRM-mapping fallback ONLY -- never used by the manual admin-driven import
UI (course_entry_import.py's own module docstring explicitly bans
fuzzy/automatic mapping for that flow; this is a deliberate, scoped
override for the fully-autonomous agent alone, decided with the product
owner 2026-10).

Policy: a high-confidence match auto-maps; anything else is skipped (never
guess-merged) -- a false-positive auto-merge (wrong university) is far
worse than a missed auto-map, which just leaves the group exactly as
unmapped as it already was, available for a human to map manually later
exactly as today.
"""

from rapidfuzz import fuzz

# Deliberately strict -- see module docstring. Calibrate against real CRM
# university names before relying on this in production; a name that only
# differs by campus/department suffix ("University of X" vs "University of
# X Business School") can legitimately score below this on purpose.
AUTO_MAP_MIN_CONFIDENCE = 92.0


def best_fuzzy_match(
    crm_university_name: str, candidates: list[tuple[str, str]]
) -> tuple[str | None, str | None, float]:
    """candidates: (master_university_id, university_name) pairs. Returns
    (master_university_id, university_name, score) for the single
    best-scoring candidate, or (None, None, 0.0) if `candidates` is empty."""
    best_id: str | None = None
    best_name: str | None = None
    best_score = 0.0
    for master_id, name in candidates:
        score = fuzz.token_set_ratio(crm_university_name, name)
        if score > best_score:
            best_id, best_name, best_score = master_id, name, score
    return best_id, best_name, best_score


def is_high_confidence(score: float) -> bool:
    return score >= AUTO_MAP_MIN_CONFIDENCE
