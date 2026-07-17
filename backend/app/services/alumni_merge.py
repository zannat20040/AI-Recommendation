"""Pass 3 of the alumni pipeline: merge N per-document extracted profiles into
ONE profile for a single Review Modal — one batch (one real student) = one
review, not one file = one review.

Pure function, no I/O. Callers pass only the documents whose pass-2 extraction
succeeded, in document order (doc_index ascending) — this module has no notion
of extraction_error.

Two merge rules:
- Optional fields coalesce to the first non-null value found, in document
  order; a conflict (more than one distinct non-null value) is reported but
  never blocks — the picked value is still returned.
- Required fields (alumni_tuition_budget_paid, and the
  {alumni_previous_major, alumni_previous_degree_level, alumni_cgpa} bundle)
  are withheld entirely on a conflict — ConfirmedProfile's existing
  required-field validation then forces staff to make an explicit choice
  rather than silently trusting a guessed default for something that feeds
  hard-filter matching downstream.

alumni_previous_degree_level is free text (documents state "Diploma",
"Postgraduate Certificate", "Associate Degree", etc., not just
bachelors/masters/phd) — the bundle is ranked against a small known-level
table (_KNOWN_LEVEL_RANK); anything not in that table is treated as
unrankable, exactly like no level being stated at all: it never wins the
ranking and never forces a blocking tie by itself, but it's always still
visible in BundleConflict.candidates for staff to read and decide manually.

A tie at the top rank is not automatically a conflict: two documents both
stating "Software Engineering, bachelors" with no CGPA in either is
agreement, not disagreement (a real case caught from production data). The
tied candidates only block when they state DIFFERENT non-null values for
major or CGPA; otherwise they're combined (first non-null per field, in
document order) instead of discarding data every source already agrees on.
"""

from typing import Any

from pydantic import BaseModel

from app.services.alumni_extraction import ExtractedAlumniProfile

# alumni_previous_degree_level is free text (documents state all sorts of
# levels: Diploma, Associate Degree, Postgraduate Certificate, ...), not a
# fixed vocabulary -- this is a small table of well-known level names for
# ranking the bundle by "highest previous degree". Anything not in here
# ranks 0 ("unrankable"), same as no level stated at all: it never wins the
# ranking and never forces a blocking tie, but it's still returned in
# `candidates` for the informational/manual-review view.
_KNOWN_LEVEL_RANK: dict[str, int] = {
    "certificate": 1,
    "diploma": 2,
    "associate degree": 2,
    "foundation degree": 2,
    "advanced diploma": 3,
    "bachelors": 4,
    "bachelor's": 4,
    "bachelor's degree": 4,
    "undergraduate": 4,
    "postgraduate certificate": 5,
    "postgraduate diploma": 5,
    "masters": 6,
    "master's": 6,
    "master's degree": 6,
    "postgraduate": 6,
    "phd": 7,
    "doctorate": 7,
    "doctoral degree": 7,
}


def _rank_for_level(level: str | None) -> int:
    if level is None:
        return 0
    return _KNOWN_LEVEL_RANK.get(level.strip().lower(), 0)


_OPTIONAL_SCALAR_FIELDS = (
    "alumni_ielts_score",
    "alumni_moi_accepted",
    "alumni_work_experience_years",
    "alumni_publications_count",
    "alumni_study_gap_years",
    "alumni_got_scholarship",
    "alumni_scholarship_amount",
)
_REQUIRED_SCALAR_FIELDS = ("alumni_tuition_budget_paid",)
_LIST_UNION_FIELDS = ("alumni_original_pref_countries", "alumni_visa_rejection_history")


class DocumentProfile(BaseModel):
    upload_id: str
    original_filename: str
    profile: ExtractedAlumniProfile


class DocumentRef(BaseModel):
    upload_id: str
    original_filename: str


class ConflictOption(BaseModel):
    value: Any
    sources: list[DocumentRef]  # every document that stated this exact value


class FieldConflict(BaseModel):
    field: str
    blocking: bool  # required field -> chosen_value is withheld (None)
    chosen_value: Any
    options: list[ConflictOption]  # len >= 2 distinct values, first-appearance order


class BundleCandidate(BaseModel):
    upload_id: str
    original_filename: str
    alumni_previous_major: str | None
    alumni_previous_degree_level: str | None
    alumni_cgpa: float | None
    rank: int  # 0 if degree_level unstated or unrecognized, else _KNOWN_LEVEL_RANK[level]


class BundleConflict(BaseModel):
    blocking: bool  # True when >=2 candidates tie at the top rank
    chosen: BundleCandidate
    candidates: list[BundleCandidate]


class MergedProfile(BaseModel):
    profile: ExtractedAlumniProfile
    conflicts: list[FieldConflict]
    bundle_conflict: BundleConflict | None = None


def merge_documents(documents: list[DocumentProfile]) -> MergedProfile:
    merged: dict[str, Any] = {}
    conflicts: list[FieldConflict] = []

    for field in _OPTIONAL_SCALAR_FIELDS:
        chosen, conflict = _merge_scalar(field, documents, blocking=False)
        merged[field] = chosen
        if conflict is not None:
            conflicts.append(conflict)

    for field in _REQUIRED_SCALAR_FIELDS:
        chosen, conflict = _merge_scalar(field, documents, blocking=True)
        merged[field] = chosen
        if conflict is not None:
            conflicts.append(conflict)

    bundle = _merge_bundle(documents)
    merged["alumni_previous_major"] = bundle.chosen.alumni_previous_major
    merged["alumni_previous_degree_level"] = bundle.chosen.alumni_previous_degree_level
    merged["alumni_cgpa"] = bundle.chosen.alumni_cgpa
    bundle_conflict = bundle if len(bundle.candidates) > 1 else None

    for field in _LIST_UNION_FIELDS:
        merged[field] = _merge_list(field, documents)

    return MergedProfile(
        profile=ExtractedAlumniProfile(**merged),
        conflicts=conflicts,
        bundle_conflict=bundle_conflict,
    )


def _merge_scalar(
    field: str, documents: list[DocumentProfile], *, blocking: bool
) -> tuple[Any, FieldConflict | None]:
    chosen: Any = None
    options: list[ConflictOption] = []
    for doc in documents:
        value = getattr(doc.profile, field)
        if value is None:
            continue
        if chosen is None:
            chosen = value
        ref = DocumentRef(upload_id=doc.upload_id, original_filename=doc.original_filename)
        match = next((opt for opt in options if opt.value == value), None)
        if match is not None:
            match.sources.append(ref)
        else:
            options.append(ConflictOption(value=value, sources=[ref]))
    if len(options) <= 1:
        return chosen, None
    if blocking:
        chosen = None
    return chosen, FieldConflict(
        field=field, blocking=blocking, chosen_value=chosen, options=options
    )


def _merge_bundle(documents: list[DocumentProfile]) -> BundleConflict:
    candidates = [
        BundleCandidate(
            upload_id=doc.upload_id,
            original_filename=doc.original_filename,
            alumni_previous_major=doc.profile.alumni_previous_major,
            alumni_previous_degree_level=doc.profile.alumni_previous_degree_level,
            alumni_cgpa=doc.profile.alumni_cgpa,
            rank=_rank_for_level(doc.profile.alumni_previous_degree_level),
        )
        for doc in documents
        if doc.profile.alumni_previous_major is not None
        or doc.profile.alumni_previous_degree_level is not None
        or doc.profile.alumni_cgpa is not None
    ]
    if not candidates:
        empty = BundleCandidate(
            upload_id="",
            original_filename="",
            alumni_previous_major=None,
            alumni_previous_degree_level=None,
            alumni_cgpa=None,
            rank=0,
        )
        return BundleConflict(blocking=False, chosen=empty, candidates=[])

    # only candidates with a RECOGNIZED level (rank > 0) can win the ranking.
    # A level that's simply unstated, or free text we don't recognize (e.g. a
    # level name not in _KNOWN_LEVEL_RANK), is treated the same way: it never
    # forces a blocking tie and never silently wins either -- it always stays
    # visible in `candidates` for the informational/manual-review view.
    ranked = [c for c in candidates if c.rank > 0]
    if ranked:
        top_rank = max(c.rank for c in ranked)
        top_ranked = [c for c in ranked if c.rank == top_rank]
        if len(top_ranked) > 1:
            # a tie at the same rank is NOT automatically a conflict -- e.g.
            # a CV and an SOP both mentioning "Software Engineering,
            # bachelors" with no CGPA in either is agreement, not
            # disagreement. Only block when the tied documents actually
            # state DIFFERENT non-null values for major or CGPA; a field
            # only one of them stated isn't a disagreement, it's just less
            # detail, so combine (first non-null per field, document order)
            # instead of discarding what staff can otherwise see agrees.
            distinct_majors = {
                c.alumni_previous_major for c in top_ranked if c.alumni_previous_major is not None
            }
            distinct_cgpas = {c.alumni_cgpa for c in top_ranked if c.alumni_cgpa is not None}
            if len(distinct_majors) > 1 or len(distinct_cgpas) > 1:
                withheld = BundleCandidate(
                    upload_id="",
                    original_filename="",
                    alumni_previous_major=None,
                    alumni_previous_degree_level=None,
                    alumni_cgpa=None,
                    rank=top_rank,
                )
                return BundleConflict(blocking=True, chosen=withheld, candidates=candidates)
            chosen = BundleCandidate(
                upload_id=top_ranked[0].upload_id,
                original_filename=top_ranked[0].original_filename,
                alumni_previous_major=next(
                    (c.alumni_previous_major for c in top_ranked if c.alumni_previous_major),
                    None,
                ),
                alumni_previous_degree_level=next(
                    (
                        c.alumni_previous_degree_level
                        for c in top_ranked
                        if c.alumni_previous_degree_level
                    ),
                    None,
                ),
                alumni_cgpa=next(
                    (c.alumni_cgpa for c in top_ranked if c.alumni_cgpa is not None), None
                ),
                rank=top_rank,
            )
        else:
            chosen = top_ranked[0]
    else:
        # no document has a recognizable level -- fall back to the first
        # non-null major, informational only, never blocking.
        chosen = next((c for c in candidates if c.alumni_previous_major is not None), candidates[0])
    return BundleConflict(blocking=False, chosen=chosen, candidates=candidates)


def _merge_list(field: str, documents: list[DocumentProfile]) -> list[str]:
    seen_lower: set[str] = set()
    result: list[str] = []
    for doc in documents:
        for value in getattr(doc.profile, field):
            key = value.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                result.append(value)
    return result
