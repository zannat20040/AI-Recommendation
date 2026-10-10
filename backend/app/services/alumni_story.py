"""Alumni pipeline, step 5's story half: a deterministic, template-built
success story from the CONFIRMED profile (never the source documents),
plus the Pinecone storage-split upsert (alumni_id + the story embedding
ONLY -- CLAUDE.md: no GPA/IELTS/etc. in vector metadata, ever).

2026-08-16: build_alumni_story_text() replaces an earlier LLM-generated
version (STORY_SYSTEM_PROMPT/generate_success_story/GeneratedStory/
StoryGenerationError, all removed) -- real-investigated to be templatable
without loss: the 5 real stories the LLM had generated were concatenated
factual sentences in a fixed order, no real cross-fact synthesis, closed
with a generic, prompt-uninstructed "this demonstrates..." sentence. The
LLM call also had two confirmed, real quality bugs a template fixes by
construction, not by instruction: (1) master_university_id was never
resolved to a real name before reaching the prompt, so 2 of 5 real
stories leaked the raw opaque id into the narrative; (2)
alumni_publications_count was silently omitted in 4 of 5 real stories
despite being present in every input, because the old prompt's own
"mention" list never named it. A template guarantees every field is
either stated or explicitly stated absent, every time.

Split out of app/services/alumni.py, which still owns map_outcome (the
caller of both functions here) and the ConfirmedProfile/OutcomeRequest
types build_alumni_story_text takes as input -- see the TYPE_CHECKING
import below for why that dependency is deferred rather than a normal
top-level import (alumni.py -> alumni_story.py for build_alumni_story_text/
_upsert_story_embedding_sync would otherwise make this a real circular
import, the same shape search_cache.py already documents for
matching_ranking.py)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pinecone import Pinecone

from app.core.config import Settings
from app.services.gemini_embed import EMBED_TASK_DOCUMENT, get_embedder

if TYPE_CHECKING:
    from app.services.alumni import ConfirmedProfile, OutcomeRequest


def _normalize_casing(value: str | None) -> str | None:
    """Fixes ALL-CAPS (or near-all-caps) document-extraction artifacts in
    free-text fields without touching text that's already well-formed --
    blindly title-casing an already-good "Bachelor of Science" would
    wrongly capitalize "of" too. Gated on the ratio of uppercase letters
    (>80%), not a strict str.isupper() check, specifically so a string
    like "SECOMm CLASS HONOUR CUPPER DIVISION" (one stray lower-cased
    letter from a real extraction error, confirmed in real dev data)
    still gets its casing fixed. Whitespace-trimmed either way. NEVER
    spell-corrects -- a typo inside an all-caps string is preserved,
    only its casing changes."""
    if value is None:
        return None
    value = value.strip()
    letters = [c for c in value if c.isalpha()]
    if not letters:
        return value
    upper_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
    return value.title() if upper_ratio > 0.8 else value


def build_alumni_story_text(
    profile: ConfirmedProfile, outcome: OutcomeRequest, university_name: str
) -> str:
    """Deterministic replacement for the old LLM call -- see this module's
    own docstring for why. Every field the old STORY_SYSTEM_PROMPT asked
    for is covered here as its own sentence/clause, always emitted
    (present-fact or explicit-absence) rather than left to model judgment.
    Nationality and current-residence-country get their OWN independently-
    conditional clauses -- structurally incapable of the nationality/
    residence conflation confirmed in 2 of 5 real LLM-generated stories
    (stating a residence-only country as if it were the person's
    nationality). No closing/editorializing sentence, matching
    approved_corpus.py's own _build_embeddable_text() plain style.

    university_name is NOT casing-normalized -- it comes from the curated
    university_metadata table (admin-entered/reviewed), not the noisy
    document-extraction pipeline previous_major/previous_degree_level/
    grade_descriptor come from, and a real short institution acronym
    would be wrongly mangled by title-casing (e.g. "UCL" -> "Ucl")."""
    sentences: list[str] = []

    sentences.append(
        f"The student was accepted into {outcome.enrolled_course} "
        f"({outcome.degree_level}) at {university_name} for the {outcome.intake} intake."
    )

    if profile.alumni_nationality:
        sentences.append(f"The student's nationality is {profile.alumni_nationality}.")
    if profile.alumni_current_residence_country:
        sentences.append(
            f"The student currently resides in {profile.alumni_current_residence_country}."
        )

    previous_major = _normalize_casing(profile.alumni_previous_major)
    previous_degree_level = _normalize_casing(profile.alumni_previous_degree_level)
    grade_descriptor = _normalize_casing(profile.alumni_grade_descriptor)

    if previous_major or previous_degree_level:
        if previous_degree_level and previous_major:
            degree_sentence = (
                f"They previously completed a {previous_degree_level} in {previous_major}"
            )
        elif previous_degree_level:
            degree_sentence = f"They previously completed a {previous_degree_level}"
        else:
            degree_sentence = f"They previously studied {previous_major}"
        if profile.alumni_previous_degree_completion_year:
            degree_sentence += f", completed in {profile.alumni_previous_degree_completion_year}"
        grade_bits = []
        if profile.alumni_cgpa is not None:
            grade_bits.append(f"a CGPA of {profile.alumni_cgpa}")
        if grade_descriptor:
            grade_bits.append(grade_descriptor)
        if grade_bits:
            degree_sentence += f", achieving {' and '.join(grade_bits)}"
        sentences.append(degree_sentence + ".")

    if profile.alumni_english_test_type and profile.alumni_english_test_score is not None:
        sentences.append(
            f"They met the English requirement with a "
            f"{profile.alumni_english_test_type.upper()} score of "
            f"{profile.alumni_english_test_score}."
        )
    elif profile.alumni_moi_accepted:
        sentences.append(
            "The English requirement was satisfied through a Medium of " "Instruction (MOI) letter."
        )
    elif profile.alumni_english_requirement_waived:
        sentences.append("The English proficiency requirement was waived for this applicant.")
    else:
        sentences.append(
            "No English proficiency test score, MOI letter, or waiver was "
            "recorded for this applicant."
        )

    years = profile.alumni_work_experience_years or 0
    sentences.append(
        f"They had {years} year{'s' if years != 1 else ''} of prior work experience."
        if years
        else "They had no prior full-time work experience."
    )

    pubs = profile.alumni_publications_count or 0
    sentences.append(
        f"They had {pubs} academic publication{'s' if pubs != 1 else ''}."
        if pubs
        else "They had no academic publications."
    )

    if profile.alumni_got_scholarship:
        sentences.append(
            f"They were awarded a scholarship of £{profile.alumni_scholarship_amount}."
            if profile.alumni_scholarship_amount
            else "They were awarded a scholarship for this program."
        )
    else:
        sentences.append("No scholarship was awarded for this program.")

    sentences.append(
        f"They had a prior visa rejection history with: "
        f"{', '.join(profile.alumni_visa_rejection_history)}."
        if profile.alumni_visa_rejection_history
        else "They had no prior visa rejection history."
    )

    return " ".join(sentences)


def _upsert_story_vector_sync(settings: Settings, alumni_id: str, values: list[float]) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    pinecone.Index(settings.pinecone_alumni_index).upsert(
        vectors=[
            {
                "id": alumni_id,
                "values": values,
                # the storage split, enforced: ONLY alumni_id in metadata.
                # GPA/IELTS/etc. live in Postgres alone (CLAUDE.md).
                "metadata": {"alumni_id": alumni_id},
            }
        ]
    )


async def upsert_story_embedding(settings: Settings, alumni_id: str, story: str) -> None:
    embedder = get_embedder(settings)
    embeddings = await embedder.embed_batch([story], task_type=EMBED_TASK_DOCUMENT)
    await asyncio.to_thread(_upsert_story_vector_sync, settings, alumni_id, embeddings[0])
