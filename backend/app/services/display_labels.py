"""Shared plain-language display labels for machine-readable enum/boolean
values already surfaced to admin/CRM consumers (the admin record-visibility
plan -- roadmap.md §9.15/§9.16/§9.17). A single source of truth so this
mapping is never duplicated between the /admin/records response and
anywhere else `path`/`meets_threshold`/`review_status` gets shown.

Deliberately additive, never a replacement: every raw machine-readable
value (matching.py's MatchResult.path enum, RankedCandidate.meets_threshold
bool, student_submission_ai_responses.review_status) stays exactly as-is in
every response -- these functions only produce a second, human-readable
string alongside it. Changing wording here never risks matching.py's own
logic/tests, since nothing here is imported by or affects that module.
"""

_PATH_LABELS = {
    "alumni_precedent": "Based on a similar student's outcome",
    "approved_prior_suggestion": "Based on a similar student's counsellor-approved recommendation",
    "university_fallback": "Based on matching the student's profile against university data",
    "no_match": "No strong match was found",
}


def path_label(path: str) -> str:
    """Falls back to the raw value itself for a path this mapping doesn't
    yet recognize (e.g. a future new path added to matching.py before this
    module is updated) -- never raises, never silently blanks a real value."""
    return _PATH_LABELS.get(path, path)


def review_status_label(review_status: str | None) -> str:
    """Matches the exact wording the admin /records page already used
    client-side (ReviewBadge) -- moved here so a CRM/API consumer gets the
    same plain label without reinventing the null -> "Unreviewed" mapping
    themselves."""
    if review_status == "approved":
        return "Approved"
    if review_status == "flagged":
        return "Flagged"
    return "Unreviewed"


def priority_label(priority: str | None) -> str:
    """NULL covers both a submission created before the priority column
    existed and (document-upload flow only) one still sitting at its
    submit_documents() draft stage, before the review screen actually asks
    this question. Displayed as "Low" -- the safe, non-urgent default --
    rather than a separate "Unknown" label; this is a display simplification
    only, never written back as a real stored "low" answer."""
    if priority == "high":
        return "High"
    return "Low"


_CANDIDATE_SOURCE_TO_PATH = {
    "alumni": "alumni_precedent",
    "approved_corpus": "approved_prior_suggestion",
    "fallback": "university_fallback",
}


def candidate_source_label(source: str) -> str:
    """Real bug fix (2026-08-02): a single response can now genuinely mix
    all three matching tiers (alumni-backed, approved-corpus-backed, and
    plain-fallback candidates all in one ranked_candidates list), so the
    RESPONSE-level path_label alone is no longer enough to tell a
    counsellor/student which tier a SPECIFIC candidate actually came from --
    before this, a real approved-corpus candidate was showing the generic
    fallback label, with no way to know it was a real, admin-approved
    precedent. Reuses path_label's own real strings (never a second,
    independently-maintained wording) -- a candidate's source is
    conceptually the exact same three tiers a response's overall `path`
    already names, just at per-candidate granularity."""
    return path_label(_CANDIDATE_SOURCE_TO_PATH.get(source, source))


def candidate_confidence_label(meets_threshold: bool) -> str:
    """ "Strong match", not "Confirmed match" -- deliberately avoids implying
    a guarantee, consistent with the honest-hedging philosophy already built
    into REASONING_SYSTEM_PROMPT (never oversell a candidate, even a strong
    one). "Other option to consider" is the exact phrase already used
    student-side (widget/src/MatchResults.tsx's CandidateCard), reused
    verbatim here for consistency across every surface."""
    return "Strong match" if meets_threshold else "Other option to consider"
