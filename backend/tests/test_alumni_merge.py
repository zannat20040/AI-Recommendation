"""Pass-3 merge: N per-document profiles -> ONE profile for a single review.

The merge is an AI call (app/services/alumni_merge.py) for the degree-fact
bundle and the independent scalar fields; the two list-union fields are
still merged deterministically in plain code. Tests exercise merge_documents
against a fake StructuredLLM that returns a canned _AiMergeResult, so no
network call happens."""

import asyncio
from typing import Any

import pytest

from app.services.alumni_extraction import DocumentExtraction
from app.services.alumni_merge import (
    _BUNDLE_FIELDS,
    _INDEPENDENT_SCALAR_FIELDS,
    _LIST_UNION_FIELDS,
    _PAIRED_FIELDS,
    DocumentProfile,
    DocumentRef,
    FieldSource,
    MergedProfile,
    _AiMergeResult,
    _BundleResult,
    _EnglishTestResult,
    _SourcedBool,
    _SourcedInt,
    _SourcedString,
    empty_field_sources,
    merge_documents,
)


def _doc(
    upload_id: str, filename: str, document_type: str = "certificate", **fields: object
) -> DocumentProfile:
    return DocumentProfile(
        upload_id=upload_id,
        original_filename=filename,
        profile=DocumentExtraction(document_type=document_type, **fields),
    )


_EMPTY_ENGLISH_TEST = _EnglishTestResult()
_EMPTY_SOURCED_INT = _SourcedInt()
_EMPTY_SOURCED_BOOL = _SourcedBool()
_EMPTY_SOURCED_STRING = _SourcedString()


def _ai_result(
    *,
    bundle: _BundleResult | None = None,
    english_test: _EnglishTestResult | None = None,
    alumni_moi_accepted: _SourcedBool | None = None,
    alumni_english_requirement_waived: _SourcedBool | None = None,
    alumni_nationality: _SourcedString | None = None,
    alumni_current_residence_country: _SourcedString | None = None,
    alumni_work_experience_years: _SourcedInt | None = None,
    alumni_publications_count: _SourcedInt | None = None,
    alumni_got_scholarship: _SourcedBool | None = None,
    alumni_scholarship_amount: _SourcedInt | None = None,
) -> _AiMergeResult:
    return _AiMergeResult(
        bundle=bundle or _BundleResult(),
        english_test=english_test or _EMPTY_ENGLISH_TEST,
        alumni_moi_accepted=alumni_moi_accepted or _EMPTY_SOURCED_BOOL,
        alumni_english_requirement_waived=alumni_english_requirement_waived or _EMPTY_SOURCED_BOOL,
        alumni_nationality=alumni_nationality or _EMPTY_SOURCED_STRING,
        alumni_current_residence_country=alumni_current_residence_country or _EMPTY_SOURCED_STRING,
        alumni_work_experience_years=alumni_work_experience_years or _EMPTY_SOURCED_INT,
        alumni_publications_count=alumni_publications_count or _EMPTY_SOURCED_INT,
        alumni_got_scholarship=alumni_got_scholarship or _EMPTY_SOURCED_BOOL,
        alumni_scholarship_amount=alumni_scholarship_amount or _EMPTY_SOURCED_INT,
    )


class _FakeMergeLLM:
    model = "fake-model"

    def __init__(self, result: _AiMergeResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        return self.result


class _NeverCalledLLM:
    model = "fake-model"

    async def generate_structured(self, *, system: str, user: str, schema: type) -> Any:
        raise AssertionError("the LLM must not be called when there's nothing to merge")


# ── the degree-fact bundle ──


def test_bundle_fields_come_from_the_ai_result_and_share_one_source() -> None:
    # sources are computed from the documents' OWN stated values (see
    # test_sources_come_from_documents_not_the_ai_result below), so the
    # real doc must actually state a bundle field for it to show up there
    # -- the AI result's source_upload_ids is no longer consulted at all.
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="Bachelors",
                alumni_cgpa=3.7,
                alumni_grade_descriptor="First Class Honours",
                alumni_previous_degree_completion_year=2021,
                source_upload_ids=["upl-1"],
                conflicting=False,
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "certificate.pdf",
            document_type="certificate",
            alumni_previous_major="Computer Science",
            alumni_cgpa=3.7,
        )
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_previous_major == "Computer Science"
    assert result.profile.alumni_previous_degree_level == "Bachelors"
    assert result.profile.alumni_cgpa == 3.7
    assert result.profile.alumni_grade_descriptor == "First Class Honours"
    assert result.profile.alumni_previous_degree_completion_year == 2021
    bundle_fields = (
        "alumni_previous_major",
        "alumni_previous_degree_level",
        "alumni_cgpa",
        "alumni_grade_descriptor",
        "alumni_previous_degree_completion_year",
    )
    for field in bundle_fields:
        source = result.field_sources[field]
        assert source.sources == [
            DocumentRef(upload_id="upl-1", original_filename="certificate.pdf")
        ]
        assert source.conflicting is False


def test_grade_descriptor_is_captured_independently_of_cgpa() -> None:
    """A document can state a numeric CGPA, a qualitative grade, both, or
    neither -- grade_descriptor is never conditioned on cgpa's presence."""
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_cgpa=3.75,
                alumni_grade_descriptor="First Class",  # both stated together
                source_upload_ids=["upl-1"],
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "transcript.pdf",
            document_type="transcript",
            alumni_cgpa=3.75,
            alumni_grade_descriptor="First Class",
        )
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_cgpa == 3.75
    assert result.profile.alumni_grade_descriptor == "First Class"


def test_grade_descriptor_conflict_is_detected_within_the_bundle() -> None:
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_grade_descriptor="Distinction",
                source_upload_ids=["upl-1", "upl-2"],
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "transcript-a.pdf",
            document_type="transcript",
            alumni_grade_descriptor="Distinction",
        ),
        _doc(
            "upl-2",
            "transcript-b.pdf",
            document_type="transcript",
            alumni_grade_descriptor="Merit",
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_grade_descriptor"].conflicting is True
    # the conflict is shared across the whole bundle, same as every other
    # bundle field
    assert result.field_sources["alumni_cgpa"].conflicting is True


def test_bundle_conflicting_flag_applies_to_every_bundle_field_identically() -> None:
    # conflicting is computed from the documents' own raw values (see
    # test_conflicting_flag_is_computed_from_raw_values_not_the_ai below),
    # so the two same-tier certificates must genuinely disagree here -- the
    # AI's own conflicting=True is set for realism but is not what drives it.
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="Bachelors",
                alumni_cgpa=3.7,
                source_upload_ids=["upl-1", "upl-2"],
                conflicting=True,
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "certificate-a.pdf",
            document_type="certificate",
            alumni_previous_major="Computer Science",
            alumni_cgpa=3.7,
        ),
        _doc(
            "upl-2",
            "certificate-b.pdf",
            document_type="certificate",
            alumni_previous_major="Electrical Engineering",
            alumni_cgpa=3.2,
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    for field in (
        "alumni_previous_major",
        "alumni_previous_degree_level",
        "alumni_cgpa",
        "alumni_previous_degree_completion_year",
    ):
        source = result.field_sources[field]
        assert source.conflicting is True
        assert {ref.upload_id for ref in source.sources} == {"upl-1", "upl-2"}


# ── conflicting is computed from raw values, never trusted from the AI ──


def test_conflicting_flag_is_computed_from_raw_values_not_the_ai() -> None:
    """Regression test: duplicate uploads of the same file (or any two
    documents that genuinely state the SAME value) must never be flagged
    as conflicting, even when the AI's own self-reported conflicting flag
    is (wrongly) True. Comparing simple value equality doesn't need a
    model call, and a cheap/free-tier model has been observed getting
    this wrong -- reporting conflicting=true merely because 2+ documents
    state a field, regardless of whether the values actually agree."""
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_previous_major="Computer Science",
                alumni_previous_degree_level="Bachelors",
                alumni_cgpa=3.7,
                source_upload_ids=["upl-1", "upl-2"],
                conflicting=True,  # the AI (wrongly) claims a conflict
            ),
            alumni_work_experience_years=_SourcedInt(
                value=2, source_upload_ids=["upl-1", "upl-2"], conflicting=True
            ),
        )
    )
    docs = [
        _doc(
            "upl-1",
            "transcript.pdf",
            document_type="transcript",
            alumni_previous_major="Computer Science",
            alumni_cgpa=3.7,
            alumni_work_experience_years=2,
        ),
        _doc(
            "upl-2",
            "transcript-duplicate.pdf",  # a duplicate upload of the same document
            document_type="transcript",
            alumni_previous_major="Computer Science",
            alumni_cgpa=3.7,
            alumni_work_experience_years=2,
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_previous_major"].conflicting is False
    assert result.field_sources["alumni_cgpa"].conflicting is False
    assert result.field_sources["alumni_work_experience_years"].conflicting is False


def test_bundle_conflicting_only_compares_the_authoritative_tier() -> None:
    """A supplementary document (e.g. a CV) stating a different major than
    the authoritative transcript is not a conflict -- only documents at
    the SAME authority tier can genuinely disagree."""
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc(
            "upl-1",
            "transcript.pdf",
            document_type="transcript",
            alumni_previous_major="Computer Science",
        ),
        _doc(
            "upl-2",
            "cv.pdf",
            document_type="cv",
            alumni_previous_major="Something Else Entirely",
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_previous_major"].conflicting is False


def test_conflict_check_is_case_insensitive_and_trims_whitespace() -> None:
    """ "EDUCATIONAL TECHNOLOGY" and "Educational Technology" are the same
    fact, just differently cased (e.g. by OCR/rendering differences
    between two scans of the same certificate) -- not a genuine
    disagreement between sources."""
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc(
            "upl-1",
            "certificate-a.pdf",
            document_type="certificate",
            alumni_previous_major="EDUCATIONAL TECHNOLOGY",
        ),
        _doc(
            "upl-2",
            "certificate-b.pdf",
            document_type="certificate",
            alumni_previous_major="  Educational Technology  ",
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_previous_major"].conflicting is False


def test_conflict_check_still_fires_on_genuinely_different_values_regardless_of_case() -> None:
    """Case-insensitivity must not mask a real disagreement."""
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc(
            "upl-1",
            "certificate-a.pdf",
            document_type="certificate",
            alumni_previous_major="EDUCATIONAL TECHNOLOGY",
        ),
        _doc(
            "upl-2",
            "certificate-b.pdf",
            document_type="certificate",
            alumni_previous_major="electrical engineering",
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_previous_major"].conflicting is True


def test_bundle_sources_include_every_contributing_document_not_just_the_ai_pick() -> None:
    """Regression test for the exact BENSON_RUTH scenario: two identical
    certificates agree with each other, but a THIRD (differently-scanned)
    certificate in the same authority tier states a genuinely different
    completion year. conflicting=true is correct -- but sources must list
    every document that actually contributed a bundle value, including
    the one responsible for the disagreement, not just whichever two the
    AI cited as its chosen value's source. Otherwise a reviewer sees
    "certificate-a, certificate-b" for a conflict that's actually caused
    by certificate-c, which never appears at all."""
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_previous_major="Educational Technology",
                alumni_previous_degree_completion_year=2023,
                # the AI only cites the duplicate pair as its source --
                # NOT certificate-c, the actual disagreeing document
                source_upload_ids=["upl-1", "upl-2"],
                conflicting=True,
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "certificate-a.pdf",
            document_type="certificate",
            alumni_previous_major="EDUCATIONAL TECHNOLOGY",
            alumni_previous_degree_completion_year=2023,
        ),
        _doc(
            "upl-2",
            "certificate-b.pdf",
            document_type="certificate",
            alumni_previous_major="EDUCATIONAL TECHNOLOGY",
            alumni_previous_degree_completion_year=2023,
        ),
        _doc(
            "upl-3",
            "certificate-c.pdf",
            document_type="certificate",
            alumni_previous_major="Educational Technology",
            alumni_previous_degree_completion_year=2025,  # the real disagreement
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    source = result.field_sources["alumni_previous_degree_level"]  # any bundle field -- shared
    assert source.conflicting is True
    assert {ref.upload_id for ref in source.sources} == {"upl-1", "upl-2", "upl-3"}
    filenames = {ref.original_filename for ref in source.sources}
    assert "certificate-c.pdf" in filenames  # the actual disagreeing document is visible


def test_bundle_with_no_document_stating_anything_is_empty_not_an_error() -> None:
    llm = _FakeMergeLLM(_ai_result())
    docs = [_doc("upl-1", "recommendation.pdf", document_type="recommendation_letter")]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_previous_major is None
    assert result.profile.alumni_cgpa is None
    assert result.field_sources["alumni_previous_major"].sources == []
    assert result.field_sources["alumni_previous_major"].conflicting is False


# ── independent scalar fields ──


def test_independent_scalar_gets_its_own_value_and_source() -> None:
    # sources come from the documents' own stated values now, not the AI's
    # source_upload_ids -- upl-2 must actually state the publications count.
    llm = _FakeMergeLLM(
        _ai_result(
            alumni_publications_count=_SourcedInt(
                value=2, source_upload_ids=["upl-2"], conflicting=False
            )
        )
    )
    docs = [
        _doc("upl-1", "certificate.pdf", document_type="certificate"),
        _doc("upl-2", "cv.pdf", document_type="cv", alumni_publications_count=2),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_publications_count == 2
    source = result.field_sources["alumni_publications_count"]
    assert source.sources == [DocumentRef(upload_id="upl-2", original_filename="cv.pdf")]
    assert source.conflicting is False
    # an untouched independent field stays empty, not accidentally populated
    assert result.field_sources["alumni_work_experience_years"].sources == []


# ── the English-test pair: resolved together, no authority tier ──


def test_english_test_pair_is_resolved_together_and_shares_one_source() -> None:
    llm = _FakeMergeLLM(
        _ai_result(
            english_test=_EnglishTestResult(
                test_type="pte", score=65, source_upload_ids=["upl-1"], conflicting=False
            )
        )
    )
    docs = [
        _doc(
            "upl-1",
            "score_report.pdf",
            document_type="other",
            alumni_english_test_type="pte",
            alumni_english_test_score=65,
        )
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_english_test_type == "pte"
    assert result.profile.alumni_english_test_score == 65
    # both fields point at the exact same FieldSource -- never sourced/
    # conflict-checked independently of each other, unlike a plain scalar
    type_source = result.field_sources["alumni_english_test_type"]
    score_source = result.field_sources["alumni_english_test_score"]
    assert type_source == score_source
    assert type_source.sources == [
        DocumentRef(upload_id="upl-1", original_filename="score_report.pdf")
    ]


def test_english_test_pair_has_no_certificate_transcript_preference() -> None:
    """Unlike the degree-fact bundle, a supplementary document's (cv/sop)
    English test score is NOT demoted just because a certificate/transcript
    exists in the batch and says nothing about it -- an authority tier makes
    no sense here, since a score report is its own standalone document."""
    llm = _FakeMergeLLM(
        _ai_result(
            english_test=_EnglishTestResult(
                test_type="toefl", score=100, source_upload_ids=["upl-2"], conflicting=False
            )
        )
    )
    docs = [
        _doc("upl-1", "certificate.pdf", document_type="certificate"),
        _doc(
            "upl-2",
            "cv.pdf",
            document_type="cv",
            alumni_english_test_type="toefl",
            alumni_english_test_score=100,
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_english_test_type == "toefl"
    assert result.profile.alumni_english_test_score == 100
    assert result.field_sources["alumni_english_test_type"].conflicting is False
    assert result.field_sources["alumni_english_test_type"].sources == [
        DocumentRef(upload_id="upl-2", original_filename="cv.pdf")
    ]


def test_independent_scalar_conflicting_flag_is_independent_of_the_bundle() -> None:
    # conflicting is computed from raw values (see _bundle_conflicting/
    # _scalar_conflicting), so the two docs must genuinely disagree on
    # work_experience_years for that assertion to hold; the bundle field
    # (cgpa) is only stated once, so it's never conflicting regardless.
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(alumni_cgpa=3.7, source_upload_ids=["upl-1"], conflicting=False),
            alumni_work_experience_years=_SourcedInt(
                value=2, source_upload_ids=["upl-1", "upl-2"], conflicting=True
            ),
        )
    )
    docs = [
        _doc("upl-1", "cv.pdf", document_type="cv", alumni_work_experience_years=2),
        _doc("upl-2", "sop.pdf", document_type="sop", alumni_work_experience_years=5),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_cgpa"].conflicting is False
    assert result.field_sources["alumni_work_experience_years"].conflicting is True


def test_boolean_scalar_false_is_a_real_value_not_missing() -> None:
    # alumni_moi_accepted=False is a real STATED value, not "not stated" --
    # it must still show up in sources despite being falsy.
    llm = _FakeMergeLLM(
        _ai_result(
            alumni_moi_accepted=_SourcedBool(
                value=False, source_upload_ids=["upl-1"], conflicting=False
            )
        )
    )
    docs = [_doc("upl-1", "cv.pdf", document_type="cv", alumni_moi_accepted=False)]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_moi_accepted is False
    assert result.field_sources["alumni_moi_accepted"].sources != []


# ── sources come from the documents' own data, immune to a hallucinated
# or otherwise-wrong AI-reported source_upload_ids ──


def test_sources_are_computed_from_documents_ignoring_ai_reported_upload_ids() -> None:
    """The AI's bundle.source_upload_ids references a document that
    doesn't exist in this batch at all -- since sources are now computed
    from the real documents' own stated values, not from that list, a
    hallucinated (or simply wrong) reference has no effect whatsoever."""
    llm = _FakeMergeLLM(
        _ai_result(
            bundle=_BundleResult(
                alumni_cgpa=3.7,
                source_upload_ids=["upl-does-not-exist"],
                conflicting=False,
            )
        )
    )
    docs = [_doc("upl-1", "certificate.pdf", document_type="certificate", alumni_cgpa=3.7)]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources["alumni_cgpa"].sources == [
        DocumentRef(upload_id="upl-1", original_filename="certificate.pdf")
    ]


# ── list-union fields: deterministic, no AI involved ──


def test_list_union_fields_are_merged_deterministically_not_by_the_ai() -> None:
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc(
            "upl-1",
            "cv.pdf",
            document_type="cv",
            alumni_original_pref_countries=["Canada", "UK"],
        ),
        _doc(
            "upl-2",
            "sop.pdf",
            document_type="sop",
            alumni_original_pref_countries=["canada", "Australia"],  # dedupe, case-insensitive
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_original_pref_countries == ["Canada", "UK", "Australia"]
    source = result.field_sources["alumni_original_pref_countries"]
    assert {ref.upload_id for ref in source.sources} == {"upl-1", "upl-2"}
    assert source.conflicting is False
    # the AI's own output has no bearing on list-union fields
    assert llm.calls[0]["schema"] is _AiMergeResult


def test_list_union_field_with_nothing_stated_has_no_sources() -> None:
    llm = _FakeMergeLLM(_ai_result())
    docs = [_doc("upl-1", "certificate.pdf", document_type="certificate")]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_visa_rejection_history == []
    assert result.field_sources["alumni_visa_rejection_history"].sources == []


def test_preferred_subjects_and_intakes_are_merged_deterministically_not_by_the_ai() -> None:
    """Same pattern as alumni_original_pref_countries -- these are interest
    signals, not binding facts needing an AI judgment call."""
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc(
            "upl-1",
            "sop.pdf",
            document_type="sop",
            alumni_preferred_subjects=["Data Science", "Machine Learning"],
            alumni_preferred_intakes=["September 2025"],
        ),
        _doc(
            "upl-2",
            "cv.pdf",
            document_type="cv",
            alumni_preferred_subjects=["data science"],  # dedupe, case-insensitive
            alumni_preferred_intakes=["January 2026"],
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_preferred_subjects == ["Data Science", "Machine Learning"]
    assert result.profile.alumni_preferred_intakes == ["September 2025", "January 2026"]
    # upl-2's "data science" is a case-insensitive dupe of upl-1's -- it
    # contributes nothing NEW to subjects, so only upl-1 sources that field;
    # both documents contribute distinct intakes, so both source that one.
    assert {ref.upload_id for ref in result.field_sources["alumni_preferred_subjects"].sources} == {
        "upl-1"
    }
    assert {ref.upload_id for ref in result.field_sources["alumni_preferred_intakes"].sources} == {
        "upl-1",
        "upl-2",
    }
    assert llm.calls[0]["schema"] is _AiMergeResult


# ── empty batch: no LLM call, no error ──


def test_merge_with_no_documents_returns_blank_profile_without_calling_the_llm() -> None:
    result = asyncio.run(merge_documents(_NeverCalledLLM(), []))

    assert result.profile.alumni_previous_major is None
    assert result.profile.alumni_cgpa is None
    assert result.profile.alumni_original_pref_countries == []
    assert isinstance(result, MergedProfile)
    # Every field this module ever merges must have an entry -- not a
    # hand-picked subset -- so a caller reading field_sources never sees a
    # field silently missing just because no document has been merged yet.
    assert set(result.field_sources.keys()) == set(
        _BUNDLE_FIELDS + _PAIRED_FIELDS + _INDEPENDENT_SCALAR_FIELDS + _LIST_UNION_FIELDS
    )
    for field, source in result.field_sources.items():
        assert source.sources == [], field
        assert source.conflicting is False, field


def test_empty_field_sources_matches_the_no_documents_merge_result() -> None:
    """empty_field_sources() is the single source of truth callers (e.g.
    app/services/alumni.py's _build_staged_batch) use as a placeholder when
    no merge has succeeded yet -- it must stay identical to what
    merge_documents([]) itself returns, so the two can never drift apart."""
    from_documents = asyncio.run(merge_documents(_NeverCalledLLM(), [])).field_sources
    assert empty_field_sources() == from_documents


# ── document_type flows into the AI call's input, not just the schema ──


def test_document_type_and_filenames_are_included_in_the_prompt_sent_to_the_ai() -> None:
    llm = _FakeMergeLLM(_ai_result())
    docs = [
        _doc("upl-1", "certificate.pdf", document_type="certificate", alumni_cgpa=3.7),
        _doc("upl-2", "sop.pdf", document_type="sop"),
    ]

    asyncio.run(merge_documents(llm, docs))

    user_prompt = llm.calls[0]["user"]
    assert "upl-1" in user_prompt
    assert "certificate.pdf" in user_prompt
    assert '"document_type": "certificate"' in user_prompt
    assert '"document_type": "sop"' in user_prompt
    assert "3.7" in user_prompt
    # list-union fields aren't the AI's job -- excluded from what it's shown
    assert "alumni_original_pref_countries" not in user_prompt
    assert "alumni_preferred_subjects" not in user_prompt
    assert "alumni_preferred_intakes" not in user_prompt


def test_merge_system_prompt_states_the_authority_hierarchy() -> None:
    from app.services.alumni_merge import MERGE_SYSTEM_PROMPT

    lowered = MERGE_SYSTEM_PROMPT.lower()
    assert "certificate" in lowered and "transcript" in lowered
    assert "authoritative" in lowered
    assert "sop" in lowered and "cv" in lowered and "recommendation_letter" in lowered
    assert "never" in lowered  # never withhold/guess


def test_field_source_default_is_empty_and_not_conflicting() -> None:
    source = FieldSource()
    assert source.sources == []
    assert source.conflicting is False


# ── a real (non-mocked) sanity check for the schema itself ──


def test_ai_merge_result_schema_accepts_the_shape_the_llm_must_return() -> None:
    result = _AiMergeResult(
        bundle=_BundleResult(
            alumni_previous_major="Computer Science",
            alumni_previous_degree_level="Bachelors",
            alumni_cgpa=3.7,
            alumni_previous_degree_completion_year=2021,
            source_upload_ids=["upl-1"],
            conflicting=False,
        ),
        english_test=_EnglishTestResult(test_type="ielts", score=6.5, source_upload_ids=["upl-1"]),
        alumni_moi_accepted=_SourcedBool(value=True, source_upload_ids=["upl-1"]),
        alumni_english_requirement_waived=_SourcedBool(value=False, source_upload_ids=[]),
        alumni_nationality=_SourcedString(value="Bangladeshi", source_upload_ids=["upl-1"]),
        alumni_current_residence_country=_SourcedString(
            value="United Arab Emirates", source_upload_ids=["upl-1"]
        ),
        alumni_work_experience_years=_SourcedInt(value=2, source_upload_ids=["upl-1"]),
        alumni_publications_count=_SourcedInt(value=0, source_upload_ids=[]),
        alumni_got_scholarship=_SourcedBool(value=False, source_upload_ids=["upl-1"]),
        alumni_scholarship_amount=_SourcedInt(value=0, source_upload_ids=[]),
    )
    assert result.bundle.alumni_cgpa == 3.7


def test_moi_accepted_and_english_requirement_waived_are_independent_facts() -> None:
    """A document stating one says nothing about the other -- they must be
    resolved (and sourced) completely independently, never conflated."""
    llm = _FakeMergeLLM(
        _ai_result(
            alumni_moi_accepted=_SourcedBool(
                value=True, source_upload_ids=["upl-1"], conflicting=False
            ),
            alumni_english_requirement_waived=_SourcedBool(
                value=False, source_upload_ids=[], conflicting=False
            ),
        )
    )
    docs = [
        _doc(
            "upl-1",
            "recommendation.pdf",
            document_type="recommendation_letter",
            alumni_moi_accepted=True,
        )
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_moi_accepted is True
    assert result.profile.alumni_english_requirement_waived is False
    assert result.field_sources["alumni_moi_accepted"].sources != []
    assert result.field_sources["alumni_english_requirement_waived"].sources == []


def test_nationality_residence_and_pref_countries_are_three_independent_facts() -> None:
    """A passport nationality, a current physical residence, and a study
    preference are commonly three DIFFERENT countries -- each must be
    sourced independently, never conflated with the others."""
    llm = _FakeMergeLLM(
        _ai_result(
            alumni_nationality=_SourcedString(
                value="Bangladeshi", source_upload_ids=["upl-1"], conflicting=False
            ),
            alumni_current_residence_country=_SourcedString(
                value="United Arab Emirates", source_upload_ids=["upl-2"], conflicting=False
            ),
        )
    )
    docs = [
        _doc("upl-1", "passport.pdf", document_type="other", alumni_nationality="Bangladeshi"),
        _doc(
            "upl-2",
            "experience_letter.pdf",
            document_type="other",
            alumni_current_residence_country="United Arab Emirates",
            alumni_original_pref_countries=["United Kingdom"],
        ),
    ]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.profile.alumni_nationality == "Bangladeshi"
    assert result.profile.alumni_current_residence_country == "United Arab Emirates"
    assert result.profile.alumni_original_pref_countries == ["United Kingdom"]
    assert result.field_sources["alumni_nationality"].sources == [
        DocumentRef(upload_id="upl-1", original_filename="passport.pdf")
    ]
    assert result.field_sources["alumni_current_residence_country"].sources == [
        DocumentRef(upload_id="upl-2", original_filename="experience_letter.pdf")
    ]


@pytest.mark.parametrize(
    "field",
    [
        "alumni_english_test_type",
        "alumni_english_test_score",
        "alumni_work_experience_years",
        "alumni_english_requirement_waived",
        "alumni_nationality",
        "alumni_current_residence_country",
    ],
)
def test_untouched_independent_fields_default_to_empty_source(field: str) -> None:
    llm = _FakeMergeLLM(_ai_result())
    docs = [_doc("upl-1", "certificate.pdf", document_type="certificate")]

    result = asyncio.run(merge_documents(llm, docs))

    assert result.field_sources[field].sources == []
    assert result.field_sources[field].conflicting is False
