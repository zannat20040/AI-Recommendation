"""Pass 3 of the alumni pipeline: merge N per-document extracted profiles into
ONE profile for a single Review Modal — one batch (one real student) = one
review, not one file = one review.

Unlike the deterministic rule-based merge this module used to be, this is now
an LLM call: it's given every document's Pass-2 output (DocumentExtraction —
the extracted field values plus a document_type classification) and picks a
final value per field, which document(s) it came from, and whether sources
at the SAME authority tier genuinely disagreed. Two fields are still merged
deterministically in plain code, not by the AI: alumni_original_pref_countries
and alumni_visa_rejection_history are a straightforward union-and-dedupe with
no judgment call involved, so there's no reason to spend a model call (or risk
a model mistake) on them.

Never blocks: the AI always picks a best value even when sources disagree —
`conflicting=True` on a field is a signal for the human reviewer to double-
check, not a withheld value the way the old rule-based merge withheld
required fields on conflict. Blocking on missing/conflicting DATA moved
entirely to review-submission time (ConfirmedProfile's required fields);
this pass is purely "give the reviewer the best starting point."

The degree-fact bundle (alumni_previous_major, alumni_previous_degree_level,
alumni_cgpa, alumni_grade_descriptor, alumni_previous_degree_completion_year)
is resolved TOGETHER, from one winning document (or a single tied set of
agreeing documents) — the AI is explicitly instructed never to mix e.g. major
from one certificate with CGPA from a different one, even if both are
certificates. alumni_grade_descriptor is a QUALITATIVE grade/class (e.g.
"First Class Honours", "Distinction") captured alongside — not instead of —
alumni_cgpa: a document can state either, both, or neither.

Callers (app/services/alumni.py) run this ONCE per batch, right after every
document in a bulk_upload/add_documents call finishes Pass-2 extraction, and
persist the result (alumni_batches.ai_merged_profile) — this module has no
opinion on when it's called or how the result is cached; it just does the
merge for whatever successfully-extracted documents it's given.
"""

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.services.alumni_extraction import DocumentExtraction, ExtractedAlumniProfile
from app.services.llm import StructuredLLM

_LIST_UNION_FIELDS = (
    "alumni_original_pref_countries",
    "alumni_visa_rejection_history",
    "alumni_preferred_subjects",
    "alumni_preferred_intakes",
)

# every field EXCEPT the list-union ones -- those are merged deterministically
# below, not by the AI (see module docstring).
_BUNDLE_FIELDS = (
    "alumni_previous_major",
    "alumni_previous_degree_level",
    "alumni_cgpa",
    "alumni_grade_descriptor",
    "alumni_previous_degree_completion_year",
)
# alumni_english_test_type/alumni_english_test_score are resolved TOGETHER,
# like the degree-fact bundle above -- never mix the type from one document
# with the score from a disagreeing one -- but WITHOUT that bundle's
# certificate/transcript authority-tier preference: an English test score
# report is its own standalone document, unrelated to which document proves
# the degree, so every document type is trusted equally here (matching how
# alumni_english_test_type/score already sit among the SUPPLEMENTARY fields
# in MERGE_SYSTEM_PROMPT's authority rules below).
_PAIRED_FIELDS = ("alumni_english_test_type", "alumni_english_test_score")
_INDEPENDENT_SCALAR_FIELDS = (
    "alumni_moi_accepted",
    "alumni_english_requirement_waived",
    "alumni_nationality",
    "alumni_current_residence_country",
    "alumni_work_experience_years",
    "alumni_publications_count",
    "alumni_got_scholarship",
    "alumni_scholarship_amount",
)


class DocumentProfile(BaseModel):
    upload_id: str
    original_filename: str
    profile: DocumentExtraction


class DocumentRef(BaseModel):
    upload_id: str
    original_filename: str


class FieldSource(BaseModel):
    """Every field in the merged profile gets one of these — not just
    conflicting ones. sources is empty when no document stated the field."""

    sources: list[DocumentRef] = Field(default_factory=list)
    conflicting: bool = False


class MergedProfile(BaseModel):
    profile: ExtractedAlumniProfile
    field_sources: dict[str, FieldSource]


# ── the AI call's output schema — one concrete wrapper per value type, so
# every provider's structured-output/function-calling layer sees plain
# concrete types, never a generic or a union-of-models ──


class _BundleResult(BaseModel):
    alumni_previous_major: str | None = None
    alumni_previous_degree_level: str | None = None
    alumni_cgpa: float | None = None
    alumni_grade_descriptor: str | None = None
    alumni_previous_degree_completion_year: int | None = None
    source_upload_ids: list[str] = Field(
        default_factory=list,
        description="upload_id(s) this bundle was taken from; empty if no document stated it",
    )
    conflicting: bool = Field(
        default=False,
        description="true only when documents at the SAME authority tier state genuinely "
        "different values for major/degree_level/cgpa/grade_descriptor/completion_year",
    )


class _SourcedInt(BaseModel):
    value: int | None = None
    source_upload_ids: list[str] = Field(default_factory=list)
    conflicting: bool = False


class _SourcedBool(BaseModel):
    value: bool | None = None
    source_upload_ids: list[str] = Field(default_factory=list)
    conflicting: bool = False


class _SourcedString(BaseModel):
    value: str | None = None
    source_upload_ids: list[str] = Field(default_factory=list)
    conflicting: bool = False


class _EnglishTestResult(BaseModel):
    """Mirrors _BundleResult's shape (one resolved unit, one source/conflict
    pair) for the alumni_english_test_type/alumni_english_test_score pair --
    see _PAIRED_FIELDS above for why this is its own group rather than
    joining the degree-fact bundle or the independent scalars."""

    test_type: Literal["ielts", "pte", "toefl", "other"] | None = None
    score: float | None = None
    source_upload_ids: list[str] = Field(default_factory=list)
    conflicting: bool = Field(
        default=False,
        description="true only when documents state genuinely different test_type "
        "and/or score values -- never mix a type from one document with a score "
        "from another",
    )


class _AiMergeResult(BaseModel):
    bundle: _BundleResult
    english_test: _EnglishTestResult
    alumni_moi_accepted: _SourcedBool
    alumni_english_requirement_waived: _SourcedBool
    alumni_nationality: _SourcedString
    alumni_current_residence_country: _SourcedString
    alumni_work_experience_years: _SourcedInt
    alumni_publications_count: _SourcedInt
    alumni_got_scholarship: _SourcedBool
    alumni_scholarship_amount: _SourcedInt


MERGE_SYSTEM_PROMPT = """\
You resolve ONE student's final study-abroad profile from multiple documents'
ALREADY-EXTRACTED field values (not raw text) — every document describes the
SAME real student, from a batch of their application documents.

Each document has a document_type: certificate, transcript, sop, cv,
recommendation_letter, or other.

Authority rules:
- certificate and transcript documents are AUTHORITATIVE for the degree-fact
  bundle: alumni_previous_major, alumni_previous_degree_level, alumni_cgpa,
  alumni_grade_descriptor, and alumni_previous_degree_completion_year. Prefer
  their stated values over any sop/cv/recommendation_letter/other document
  for these five fields.
- sop, cv, and recommendation_letter documents are SUPPLEMENTARY: trust them
  fully for fields no certificate/transcript covers (English test score, MOI
  acceptance, English-requirement waiver, nationality, current residence
  country, work experience, publications, scholarship), but treat them as
  LOWER-TRUST than a certificate/transcript specifically for the degree-fact
  bundle when they disagree with one.

english_test.test_type and english_test.score are a PAIR resolved TOGETHER,
the same way the degree-fact bundle is — never mix a test_type from one
document with a score from a different, disagreeing document. Unlike the
degree-fact bundle, this pair has NO certificate/transcript authority
preference: an English test score report is its own standalone document,
unrelated to whichever document proves the degree, so every document type
is trusted equally when resolving this pair. Identify the SPECIFIC test
named in the source document(s) — 'ielts', 'pte', or 'toefl' — using 'other'
only when a score is stated with no identifiable test name. Never default to
'ielts' just because it's the most common test.

alumni_moi_accepted and alumni_english_requirement_waived are DIFFERENT
facts, not two sources for the same one — resolve them independently, each
according to its own sources. A document stating one says nothing about
the other.

alumni_nationality, alumni_current_residence_country, and the (separately
deterministically-merged) alumni_original_pref_countries are THREE
DIFFERENT country facts about the same person — a passport nationality, a
current physical residence, and a study preference are commonly three
different countries. Resolve alumni_nationality and
alumni_current_residence_country independently, each from its own
sources; never infer one from the other or from a document's mention of
preferred study countries.

Rules for every field:
- Always pick a best single value. NEVER return a withheld/blocked value,
  even when sources disagree — a human reviewer sees your conflicting flag
  and can override your choice, but you must never leave it empty just
  because two documents disagree.
- Set conflicting=true ONLY when two documents at the SAME authority tier
  state genuinely DIFFERENT non-null values for that field (or, for the
  bundle, for any field in it). A value only one document stated is not a
  conflict. Two documents stating the SAME value is not a conflict.
- If no document states a field at all, its value is null and
  source_upload_ids is empty — never guess or infer a value.
- The degree-fact bundle MUST all come from the SAME source document(s) —
  never mix major from one document with CGPA from a different one, even if
  both are the same document_type.
- english_test.test_type and english_test.score MUST also come from the SAME
  source document(s) — never mix a test_type from one document with a score
  from a different, disagreeing document.
- Report source_upload_ids using the exact upload_id values given to you."""


def _merge_list(
    field: str, documents: list[DocumentProfile]
) -> tuple[list[str], list[DocumentRef]]:
    seen_lower: set[str] = set()
    values: list[str] = []
    sources: list[DocumentRef] = []
    for doc in documents:
        contributed = False
        for value in getattr(doc.profile, field):
            key = value.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                values.append(value)
                contributed = True
        if contributed:
            sources.append(
                DocumentRef(upload_id=doc.upload_id, original_filename=doc.original_filename)
            )
    return values, sources


def _document_input(doc: DocumentProfile) -> dict[str, Any]:
    return {
        "upload_id": doc.upload_id,
        "original_filename": doc.original_filename,
        "document_type": doc.profile.document_type,
        **doc.profile.model_dump(exclude=set(_LIST_UNION_FIELDS) | {"document_type"}),
    }


def _merge_user_prompt(documents: list[DocumentProfile]) -> str:
    payload = [_document_input(doc) for doc in documents]
    return f"Documents for this student:\n{json.dumps(payload, indent=2)}"


_BUNDLE_AUTHORITATIVE_TYPES = frozenset({"certificate", "transcript"})


def _has_genuine_conflict(values: list[Any]) -> bool:
    """True only when 2+ of these (possibly-None) values are actually
    present and not all equal. A field only one document stated, or where
    every document that stated it agrees, is never a conflict -- in
    particular, two documents (even duplicate uploads of the same file)
    that state the SAME value are never conflicting. String values are
    compared case-insensitively and trimmed of surrounding whitespace --
    "EDUCATIONAL TECHNOLOGY" and "Educational Technology" are the same
    fact, just differently cased by OCR/rendering, not a genuine
    disagreement between sources."""
    non_null = [v for v in values if v is not None]
    normalized = {v.strip().lower() if isinstance(v, str) else v for v in non_null}
    return len(normalized) > 1


def _bundle_tier(documents: list[DocumentProfile]) -> list[DocumentProfile]:
    """certificate/transcript documents are authoritative for the degree-
    fact bundle per MERGE_SYSTEM_PROMPT; if none exist, every document is
    considered instead."""
    tier = [d for d in documents if d.profile.document_type in _BUNDLE_AUTHORITATIVE_TYPES]
    return tier or documents


def _bundle_conflicting(documents: list[DocumentProfile]) -> bool:
    """Computed here in plain code from each document's OWN Pass-2 values
    -- never trusted from the AI's self-reported bundle.conflicting,
    since comparing simple equality doesn't need a model call, and the
    free-tier model this project uses has been observed setting
    conflicting=true merely because 2+ documents state a field, even when
    their actual values agree (e.g. duplicate uploads of the same file).
    Only compares within the SAME authority tier: a supplementary
    document's differing value is never a "conflict"."""
    tier = _bundle_tier(documents)
    return any(
        _has_genuine_conflict([getattr(d.profile, field) for d in tier]) for field in _BUNDLE_FIELDS
    )


def _bundle_sources(documents: list[DocumentProfile]) -> list[DocumentRef]:
    """Every document in the authoritative tier that stated at least one
    bundle field -- computed from the documents themselves, not the AI's
    self-reported bundle.source_upload_ids. A reviewer needs to see every
    document that actually contributed to (or disagreed within) this
    bundle, not just whichever one the AI happened to cite as the winning
    value's source -- otherwise a conflicting=true flag can point at two
    documents that actually agree, while the real disagreement comes from
    a third document the source list never mentions."""
    tier = _bundle_tier(documents)
    contributing = [
        d for d in tier if any(getattr(d.profile, field) is not None for field in _BUNDLE_FIELDS)
    ]
    return [
        DocumentRef(upload_id=d.upload_id, original_filename=d.original_filename)
        for d in contributing
    ]


def _scalar_conflicting(field: str, documents: list[DocumentProfile]) -> bool:
    """Same reasoning as _bundle_conflicting -- these fields have no
    authority tiers (every document type is trusted equally), so this
    compares raw values across ALL documents."""
    return _has_genuine_conflict([getattr(d.profile, field) for d in documents])


def _scalar_sources(field: str, documents: list[DocumentProfile]) -> list[DocumentRef]:
    """Same reasoning as _bundle_sources -- every document that actually
    stated a value for this field, not the AI's self-reported source."""
    contributing = [d for d in documents if getattr(d.profile, field) is not None]
    return [
        DocumentRef(upload_id=d.upload_id, original_filename=d.original_filename)
        for d in contributing
    ]


def _paired_conflicting(documents: list[DocumentProfile]) -> bool:
    """Like _bundle_conflicting, but for the untiered alumni_english_test_type/
    alumni_english_test_score pair (_PAIRED_FIELDS) -- every document type is
    trusted equally (no certificate/transcript preference), but the two
    fields are still checked TOGETHER as one unit: a conflict in either one
    makes the whole pair conflicting, since ExtractedAlumniProfile's own
    pairing rule guarantees any document stating one also states the other."""
    return any(
        _has_genuine_conflict([getattr(d.profile, field) for d in documents])
        for field in _PAIRED_FIELDS
    )


def _paired_sources(documents: list[DocumentProfile]) -> list[DocumentRef]:
    """Every document that stated the English-test pair -- same reasoning as
    _scalar_sources, just checking either field of the pair (they're always
    both-or-neither per ExtractedAlumniProfile's own validator)."""
    contributing = [
        d
        for d in documents
        if any(getattr(d.profile, field) is not None for field in _PAIRED_FIELDS)
    ]
    return [
        DocumentRef(upload_id=d.upload_id, original_filename=d.original_filename)
        for d in contributing
    ]


def empty_field_sources() -> dict[str, FieldSource]:
    """One empty FieldSource per field this module ever merges — the single
    source of truth for "every field a MergedProfile must have an entry for",
    so callers needing a placeholder (no successful merge yet) never have to
    hand-derive the field list themselves and risk it drifting out of sync
    with _BUNDLE_FIELDS/_PAIRED_FIELDS/_INDEPENDENT_SCALAR_FIELDS/_LIST_UNION_FIELDS
    above."""
    all_fields = _BUNDLE_FIELDS + _PAIRED_FIELDS + _INDEPENDENT_SCALAR_FIELDS + _LIST_UNION_FIELDS
    return {field: FieldSource() for field in all_fields}


async def merge_documents(llm: StructuredLLM, documents: list[DocumentProfile]) -> MergedProfile:
    if not documents:
        return MergedProfile(profile=ExtractedAlumniProfile(), field_sources=empty_field_sources())

    ai_result = await llm.generate_structured(
        system=MERGE_SYSTEM_PROMPT,
        user=_merge_user_prompt(documents),
        schema=_AiMergeResult,
    )

    bundle = ai_result.bundle
    english_test = ai_result.english_test
    profile_fields: dict[str, Any] = {
        "alumni_previous_major": bundle.alumni_previous_major,
        "alumni_previous_degree_level": bundle.alumni_previous_degree_level,
        "alumni_cgpa": bundle.alumni_cgpa,
        "alumni_grade_descriptor": bundle.alumni_grade_descriptor,
        "alumni_previous_degree_completion_year": bundle.alumni_previous_degree_completion_year,
        "alumni_english_test_type": english_test.test_type,
        "alumni_english_test_score": english_test.score,
        "alumni_moi_accepted": ai_result.alumni_moi_accepted.value,
        "alumni_english_requirement_waived": ai_result.alumni_english_requirement_waived.value,
        "alumni_nationality": ai_result.alumni_nationality.value,
        "alumni_current_residence_country": ai_result.alumni_current_residence_country.value,
        "alumni_work_experience_years": ai_result.alumni_work_experience_years.value,
        "alumni_publications_count": ai_result.alumni_publications_count.value,
        "alumni_got_scholarship": ai_result.alumni_got_scholarship.value,
        "alumni_scholarship_amount": ai_result.alumni_scholarship_amount.value,
    }

    bundle_source = FieldSource(
        sources=_bundle_sources(documents),
        conflicting=_bundle_conflicting(documents),
    )
    field_sources: dict[str, FieldSource] = {field: bundle_source for field in _BUNDLE_FIELDS}

    english_test_source = FieldSource(
        sources=_paired_sources(documents),
        conflicting=_paired_conflicting(documents),
    )
    for field in _PAIRED_FIELDS:
        field_sources[field] = english_test_source

    for field in _INDEPENDENT_SCALAR_FIELDS:
        field_sources[field] = FieldSource(
            sources=_scalar_sources(field, documents),
            conflicting=_scalar_conflicting(field, documents),
        )

    for field in _LIST_UNION_FIELDS:
        values, sources = _merge_list(field, documents)
        profile_fields[field] = values
        field_sources[field] = FieldSource(sources=sources, conflicting=False)

    return MergedProfile(
        profile=ExtractedAlumniProfile(**profile_fields), field_sources=field_sources
    )
