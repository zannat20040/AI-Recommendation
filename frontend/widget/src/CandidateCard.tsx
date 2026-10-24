import type { ComponentChildren } from "preact";
import type { RankedCandidate } from "./api";

// Static, never LLM-generated (2026-07-31 response-structure spec) --
// always shown once a real result (match or no_match) has resolved, in
// both branches below.
// 3 matching tiers a SPECIFIC candidate actually came from. Widened
// 2026-08-02 (real bug fix): alumni_id alone used to be enough (only 2
// tiers existed), but a single response can now genuinely mix all three --
// an approved-corpus candidate was showing the generic fallback label,
// with no way for a student/counsellor to know it was a real,
// counsellor-approved precedent, not a plain semantic-similarity guess.
// `source` (RankedCandidate) is the real source of truth now, not alumni_id.
function SourceLabel({ candidate }: { candidate: RankedCandidate }) {
  const text =
    candidate.source === "alumni"
      ? "Based on a similar real student's outcome"
      : candidate.source === "approved_corpus"
        ? "Based on a similar counsellor-approved recommendation"
        : "Based on matching your profile against university data";
  return (
    <p class="tw:mt-1 tw:text-[11px] tw:font-semibold tw:uppercase tw:tracking-wide tw:text-widget-ink/40">
      {text}
    </p>
  );
}

// Part A (2026-07-31): a real result now ALWAYS fills to its target count
// (3 alumni-path / 5 fallback-path) -- most/all candidates in a typical
// real response are meets_threshold=false (real investigation: every
// realistic profile tested scored zero universities above the real
// confidence bar). These two card styles must never look the same: a
// confident match stays visually prominent; a below-threshold option is
// deliberately lighter/secondary so it's never mistaken for a confirmed
// strong fit, without hiding it or making it look like a rejection.
export function CandidateCard({
  candidate,
  justificationNode,
  hideApply = false,
}: {
  candidate: RankedCandidate;
  // MatchResults passes the typed-in version of the justification while the
  // result is being revealed; omitted everywhere else (plain text, as before)
  justificationNode?: ComponentChildren;
  // held back until the justification has finished typing
  hideApply?: boolean;
}) {
  const confident = candidate.meets_threshold;
  return (
    <li
      class={
        confident
          ? "tw:rounded-lg tw:border tw:border-widget-ink/15 tw:p-3"
          : "tw:rounded-lg tw:border tw:border-dashed tw:border-widget-ink/10 tw:bg-widget-ink/2 tw:p-3 tw:opacity-80"
      }
    >
      {!confident && (
        <p class="tw:mb-1 tw:text-[10.5px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-ink/45">
          Other option to consider
        </p>
      )}
      <p class="tw:font-semibold tw:text-widget-ink">
        {candidate.rank}. {candidate.university_name}
      </p>
      <SourceLabel candidate={candidate} />
      <p class="tw:mt-1.5 tw:whitespace-pre-line tw:text-widget-ink-muted">
        {justificationNode ?? (candidate.justification || "Details unavailable for this match right now.")}
      </p>
      {candidate.apply_url && !hideApply && (
        <a
          href={candidate.apply_url}
          target="_blank"
          rel="noopener noreferrer"
          class="tw:mt-2 tw:inline-block tw:font-semibold tw:text-widget-primary tw:underline"
        >
          Apply now
        </a>
      )}
    </li>
  );
}
