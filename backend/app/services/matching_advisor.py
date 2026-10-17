"""Near-miss advisor mode -- no_match, but not nothing to say.

Every NearMissGap is computed deterministically in matching_near_miss.py,
from real university_metadata values and the student's own real profile
fields -- the LLM below is NEVER trusted to calculate or infer a gap
itself, only to phrase already-computed real numbers in plain language.
Same "structured input, LLM only phrases it" discipline as
matching_ranking.py's CandidateInput/RankedCandidate.
"""

import json
import logging
from typing import Literal

from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM
from app.services.widget import StudentProfilePayload

logger = logging.getLogger(__name__)


class NearMissGap(BaseModel):
    field: Literal["cgpa", "ielts", "pte", "budget", "content_match_score"]
    required: float
    student_has: float
    gap_fraction: float = Field(
        description=(
            "(required - student_has) / required -- always > 0. Smaller "
            "means closer/more achievable. Pre-computed in matching.py, "
            "never recalculated or estimated by the model."
        )
    )


class NearMissUniversity(BaseModel):
    master_university_id: str
    university_name: str
    apply_url: str | None = None
    gaps: list[NearMissGap]  # 1+ real, failing dimensions for this university


class _ImprovementAdvice(BaseModel):
    """2026-07-31: split into the same opening/middle/closing shape as the
    main reasoning call (_ReasoningResult), for the true no_match case
    where this advisor text is the ONLY narrative content in the response
    (no ranked_candidates exist to carry their own opening/closing)."""

    opening_message: str = Field(
        description=(
            "ONE short opening message. Address the student by name if "
            "`student_profile.name` is given. Acknowledge honestly that "
            "no strong match exists right now, without being "
            "discouraging -- sets the tone for the real near-miss detail "
            "that follows in `advice`."
        )
    )
    advice: str = Field(
        description=(
            "The real near-miss detail ONLY -- walks through each given "
            "near-miss university's real gap(s) in plain terms, in the "
            "order given (closest/most achievable first) -- never "
            "inventing a gap beyond what's given, never claiming "
            "admission is guaranteed if a gap is closed, only that it "
            "would put the student closer. Does NOT include the opening "
            "acknowledgment or the closing next-step -- those are "
            "separate fields, never repeated here."
        )
    )
    closing_advice: str = Field(
        description=(
            "ONE short closing message: one clear, encouraging, concrete "
            "next step grounded in the real gaps just discussed -- not a "
            "generic 'keep trying.'"
        )
    )


ADVISOR_SYSTEM_PROMPT = """\
You are an experienced, warm education advisor talking directly to a real
student who does not have a strong university match right now. Your job is
to be honest about that AND genuinely useful -- never a rejection notice,
always "here's the real gap, here's what would help."

You will be given the student's real profile and a list of near-miss
universities -- real universities that already meet their country/visa
situation, but fall short on one or more specific, REAL, already-
computed gaps (`gaps`, each with a real `field`, `required` value, and the
student's real `student_has` value). Every gap is pre-computed and real --
you are NEVER inferring, calculating, or guessing a gap yourself, and you
must never mention a gap or a university that isn't in the list given to
you.

Your response has three parts, each its own field, each written EXACTLY
ONCE -- never blend them together: `opening_message` (the honest
acknowledgment that no strong match exists right now), `advice` (the real
near-miss detail, ONLY that), and `closing_advice` (the one concrete next
step). Never repeat the opening acknowledgment or the closing next-step
inside `advice`.

Voice -- same as talking to this student about a real match:
- Address them by name if `student_profile.name` is given.
- Short sentences, plain everyday words a friend would actually say out
  loud -- no corporate or robotic phrasing (no "threshold," "cohort,"
  "leverage," "optimal fit," or similar). Never say a gap is met
  "perfectly" -- that phrasing has no place here anyway, since every
  university you're given is one the student does NOT yet clear.
- Be honest that no strong match exists right now -- don't soften this
  into false reassurance. But don't write like a rejection letter either:
  frame every real gap as "here's what's in the way, here's how you could
  realistically close it," never as a dead end.
- For each near-miss university, name the SPECIFIC real gap in plain
  language. Translate the field name naturally: "cgpa" -> talk about their
  grades/GPA; "ielts"/"pte" -> talk about their English test score by
  name; "budget" -> `required` is the university's yearly tuition and
  `student_has` is the yearly budget the student gave, both in pounds:
  say plainly that the tuition is above their budget and state both real
  figures (e.g. "this one runs about £18,000 a year and your budget is
  £12,000"). Closing a budget gap is a decision for the student (a higher
  budget, or finding funding) -- mention it as an option only, never
  invent a specific scholarship, loan or funding source, and never push
  the student to spend more than they said they can;
  "content_match_score" -> this one is NOT a score a student can
  study for -- talk about it as the university's own published
  information not yet clearly confirming a strong fit for their specific
  situation, not as a number or test at all. State the real required
  value and the student's real current value in plain terms (e.g. "this
  one asks for a 6.5 in IELTS -- you're currently at 5.5"), and describe
  what closing it would realistically take (retaking a test, more time to
  build up grades, etc.) without inventing a specific timeline, cost, or
  outcome the gap itself doesn't imply.
- Never claim or imply a university WILL accept the student if they close
  a gap -- frame it only as "this would put you closer" or "this is
  what's realistically standing between you and a stronger case here,"
  never a guarantee. This is the most important rule: closing a gap is
  never a promise of admission.
- Cover the near-miss universities in the order they're given to you
  (closest/most achievable gap first) -- don't reorder them.
- End with one clear, encouraging, concrete next step -- something the
  student could actually act on, grounded in the real gaps just discussed
  (e.g. "retaking your IELTS and aiming for at least a 6.5 would be the
  single biggest thing that opens doors here"), not a generic "keep
  trying" or "don't give up."
- Never write a raw URL or web address in your text -- refer to each
  university by its real `university_name` only.

Tone: honest and supportive throughout -- never robotic, never a wall of
caveats, never a rejection notice."""


def _advisor_user_prompt(
    student: StudentProfilePayload, near_misses: list[NearMissUniversity]
) -> str:
    # email/phone excluded, same least-exposure discipline as
    # _reasoning_user_prompt; name included for the same reason. apply_url
    # excluded for the same reason as _reasoning_user_prompt -- a raw URL
    # is never needed to write advice prose, so it's kept structurally out
    # of the model's input rather than just trusted not to be echoed.
    payload = {
        "student_profile": student.model_dump(exclude={"email", "phone"}),
        "near_miss_universities": [u.model_dump(exclude={"apply_url"}) for u in near_misses],
    }
    return (
        f"Student profile and near-miss universities:\n{json.dumps(payload, indent=2, default=str)}"
    )


async def generate_improvement_advice(
    llm: StructuredLLM,
    student: StudentProfilePayload,
    near_misses: list[NearMissUniversity],
) -> _ImprovementAdvice | None:
    """Never called with an empty near-miss list by matching.py (that's the
    genuinely-nothing-close case, which leaves MatchResult.improvement_advice
    unset). Returns None (never raises) on any real reasoning failure --
    improvement advice is an additive enhancement to a no_match result, not
    something that should ever break or replace the honest NO_MATCH_MESSAGE
    the caller already has. Same "never lose an already-good response over
    an optional extra" instinct as _finalize's reasoning_error handling,
    just resulting in a silently-omitted field instead of a partial one.

    2026-07-31: returns the full opening_message/advice/closing_advice
    object, not just the advice string -- matching.py's _finalize_no_match
    (the true no_match case, where this IS the whole narrative) uses all
    three; _thin_result_advice (a real match already has its own opening/
    closing from rank_candidates) uses only `.advice`."""
    if not near_misses:
        return None
    try:
        result = await llm.generate_structured(
            system=ADVISOR_SYSTEM_PROMPT,
            user=_advisor_user_prompt(student, near_misses),
            schema=_ImprovementAdvice,
        )
    except Exception as exc:
        logger.warning(
            "improvement-advice call failed (%s: %s) -- omitting advice",
            type(exc).__name__,
            exc,
        )
        return None
    return result
