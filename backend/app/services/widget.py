"""Student widget intake: Stage 1 of the matching engine (roadmap.md Sprint 6).

classify_profile() is the full Stage 1 pipeline: a minimum threshold check
(widget_threshold.py) that gates obviously-unusable submissions before
classification, then the 4-category matrix evaluator (widget_matrix.py).
The chat-intake schema and every classification result model live in
widget_schema.py; both threshold and matrix logic import their input/output
models from there. This module re-exports the names downstream code already
imports from `app.services.widget` directly, so this split changes no
import path outside of the three files it created.

Stage 2 (the actual hard-filter + alumni/university search, roadmap.md
Sprint 7) is not implemented here -- this module only produces the
classification Stage 2 would consume.
"""

from app.services.widget_matrix import evaluate_category_matrix
from app.services.widget_schema import (
    CgpaScale,
    EnglishTestSchema,
    StudentProfilePayload,
    WidgetSubmissionResponse,
    WorkExperienceSchema,
    validate_phone_format,
)
from app.services.widget_threshold import check_minimum_threshold

__all__ = [
    "CgpaScale",
    "EnglishTestSchema",
    "StudentProfilePayload",
    "WidgetSubmissionResponse",
    "WorkExperienceSchema",
    "validate_phone_format",
    "evaluate_category_matrix",
    "check_minimum_threshold",
    "classify_profile",
]


def classify_profile(profile: StudentProfilePayload) -> WidgetSubmissionResponse:
    """The full Stage 1 pipeline: threshold check, then (only if it
    passes) the category matrix. Pure function, no I/O -- Stage 2's
    search and Sprint 9's still-unbuilt session logging are separate
    concerns (no logging store is currently provisioned -- MongoDB was
    removed 2026-10 after sitting unused since it was first wired in)."""
    threshold = check_minimum_threshold(profile)
    if not threshold.passed:
        return WidgetSubmissionResponse(status="incomplete", problems=threshold.problems)
    matrix = evaluate_category_matrix(profile)
    return WidgetSubmissionResponse(
        status="classified",
        assigned_categories=matrix.assigned_categories,
        category_a=matrix.category_a,
        category_b=matrix.category_b,
        category_c=matrix.category_c,
        category_d=matrix.category_d,
    )
