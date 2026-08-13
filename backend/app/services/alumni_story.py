"""Alumni pipeline, step 5's story half: an AI-written, anonymized success
story from the CONFIRMED profile (never the source documents), plus the
Pinecone storage-split upsert (alumni_id + the story embedding ONLY --
CLAUDE.md: no GPA/IELTS/etc. in vector metadata, ever).

Split out of app/services/alumni.py, which still owns map_outcome (the
caller of both functions here) and the ConfirmedProfile/OutcomeRequest
types this module's functions take as input -- see the TYPE_CHECKING
import below for why that dependency is deferred rather than a normal
top-level import (alumni.py -> alumni_story.py for generate_success_story/
_upsert_story_embedding_sync would otherwise make this a real circular
import, the same shape search_cache.py already documents for
matching_ranking.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pinecone import Pinecone
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.services.llm import LLMRateLimitError, StructuredLLM
from app.services.pii import scan_pii

if TYPE_CHECKING:
    from app.services.alumni import ConfirmedProfile, OutcomeRequest


class StoryGenerationError(Exception):
    """The success-story LLM call failed after retries; retry the outcome call."""


class GeneratedStory(BaseModel):
    story: str = Field(description="A short anonymized success-story narrative")


STORY_SYSTEM_PROMPT = """\
You write a short, anonymized success story (120-180 words) about a student
who was accepted to study abroad, from a structured profile. It will be
embedded for similarity search against future applicants.

Rules:
- NEVER invent or include a name, email, phone number, or any identifier —
  refer to the person only as "the student".
- Mention the concrete facts that make the precedent useful: previous major,
  CGPA, English proficiency (an IELTS/PTE/TOEFL score, MOI acceptance, or a
  waived requirement), nationality, work experience, scholarship,
  visa-rejection history, and the accepted university, course and intake.
- State nationality as a plain factual detail, in the same neutral tone as
  the accepted university or course — e.g. "a Bangladeshi student accepted
  into...". NEVER frame it as a challenge, obstacle, or barrier the student
  overcame; it is descriptive context, not a narrative device.
- Plain factual tone; no marketing language."""


def _story_user_prompt(profile: ConfirmedProfile, outcome: OutcomeRequest) -> str:
    """The story input is ONLY the confirmed profile + outcome — never documents."""
    return (
        "Confirmed anonymized profile:\n"
        f"{profile.model_dump_json(indent=2)}\n\n"
        "Accepted outcome:\n"
        f"{outcome.model_dump_json(indent=2)}"
    )


async def generate_success_story(
    llm: StructuredLLM, profile: ConfirmedProfile, outcome: OutcomeRequest
) -> str:
    from app.services.alumni import PiiInInputError  # see the TYPE_CHECKING note above

    try:
        result = await llm.generate_structured(
            system=STORY_SYSTEM_PROMPT,
            user=_story_user_prompt(profile, outcome),
            schema=GeneratedStory,
        )
    except LLMRateLimitError as exc:
        raise StoryGenerationError(
            f"story generation is rate-limited ({exc}) — retry the outcome call shortly"
        ) from exc
    story = result.story.strip()
    findings = scan_pii(story)
    if findings:
        # the exit guard: a story with PII-looking content is never stored
        raise PiiInInputError("the generated story", findings)
    return story


def _upsert_story_embedding_sync(settings: Settings, alumni_id: str, story: str) -> None:
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    embeddings = pinecone.inference.embed(
        model=settings.pinecone_embed_model,
        inputs=[story],
        parameters={"input_type": "passage", "truncate": "END"},
    )
    pinecone.Index(settings.pinecone_alumni_index).upsert(
        vectors=[
            {
                "id": alumni_id,
                "values": embeddings[0].values,
                # the storage split, enforced: ONLY alumni_id in metadata.
                # GPA/IELTS/etc. live in Postgres alone (CLAUDE.md).
                "metadata": {"alumni_id": alumni_id},
            }
        ]
    )
