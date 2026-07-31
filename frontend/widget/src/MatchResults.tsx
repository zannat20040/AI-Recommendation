import type { MatchResult, RankedCandidate } from "./api";

// Static, never LLM-generated (2026-07-31 response-structure spec) --
// always shown once a real result (match or no_match) has resolved, in
// both branches below.
function BookingBlock() {
  return (
    <p class="tw:mt-4 tw:text-[12.5px] tw:leading-normal tw:text-widget-ink/60">
      Want more guidance? Book a free session with our counsellors:{" "}
      <a
        href="https://shabujglobal.com/apply"
        target="_blank"
        rel="noopener noreferrer"
        class="tw:font-semibold tw:text-widget-brand tw:underline"
      >
        Book now
      </a>
    </p>
  );
}

// Part C (2026-07-31): honest, visible label distinguishing which of the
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

// Complementary to Stage 1's own regex-based gibberish check (widget.py's
// _looks_like_gibberish, roadmap.md §9.17): a gentle notice, not an error --
// the student's real result still renders below it. Rendered above
// opening_message in both branches below since data_quality_note is sourced
// from the SAME reasoning call that also produces opening_message/closing_advice.
function DataQualityNote({ note }: { note: string }) {
  return (
    <div class="tw:mb-3 tw:rounded-lg tw:border tw:border-widget-ink/20 tw:bg-widget-ink/5 tw:p-3">
      <p class="tw:text-widget-ink/80">{note}</p>
    </div>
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
function CandidateCard({ candidate }: { candidate: RankedCandidate }) {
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
      <p class="tw:font-semibold tw:text-white">
        {candidate.rank}. {candidate.university_name}
      </p>
      <SourceLabel candidate={candidate} />
      <p class="tw:mt-1.5 tw:whitespace-pre-line tw:text-widget-ink/80">
        {candidate.justification || "Details unavailable for this match right now."}
      </p>
      {candidate.apply_url && (
        <a
          href={candidate.apply_url}
          target="_blank"
          rel="noopener noreferrer"
          class="tw:mt-2 tw:inline-block tw:font-semibold tw:text-widget-brand tw:underline"
        >
          Apply now
        </a>
      )}
    </li>
  );
}

// Rendered below ClassificationResult in both flows' terminal "result"
// phase, once a POST /matching/search call has resolved (or failed --
// `error` is shown as a plain note with a real retry button, never sent to
// the hard error screen, since a Stage 2 hiccup shouldn't take away the
// Stage 1 result the student already earned). searchMatchesWithRetry
// (api.ts) already does one silent automatic retry before `error` is ever
// set here -- this component's own "Try again" is the manual second line
// of defense if that retry also fails, not a duplicate of it.
export function MatchResults({
  loading,
  result,
  error,
  onRetry,
}: {
  loading: boolean;
  result: MatchResult | null;
  error: string | null;
  onRetry: () => void;
}) {
  if (loading) {
    return (
      <p class="tw:mt-4 tw:font-semibold tw:text-white">
        Finding your best-fit universities…
      </p>
    );
  }
  if (error) {
    return (
      <div class="tw:mt-4">
        <p class="tw:text-widget-ink/80">
          We couldn&apos;t fetch your matches right now. Your profile is saved --
          no need to start over.
        </p>
        <button
          type="button"
          onClick={onRetry}
          class="tw:mt-2.5 tw:rounded-lg tw:border tw:border-widget-brand/40 tw:px-4 tw:py-2 tw:text-[13px] tw:font-bold tw:text-widget-brand-tint tw:outline-none tw:hover:bg-widget-brand/10"
        >
          Try again
        </button>
      </div>
    );
  }
  if (!result) return null;

  if (result.path === "no_match" || result.ranked_candidates.length === 0) {
    return (
      <div class="tw:mt-4">
        {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
        {result.opening_message && (
          <p class="tw:font-semibold tw:text-white">{result.opening_message}</p>
        )}
        <p class="tw:mt-1 tw:text-widget-ink/80">
          {result.message ??
            "No strong match was found among current alumni or university records for this profile."}
        </p>
        {/* Guidance, not a match -- visually distinct (accent border/label)
            from a ranked-match card so it's never mistaken for one. */}
        {result.improvement_advice && (
          <div class="tw:mt-3 tw:rounded-lg tw:border tw:border-widget-brand/30 tw:bg-widget-brand/5 tw:p-3">
            <p class="tw:text-[11px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-brand">
              Advisor note
            </p>
            <p class="tw:mt-1 tw:text-widget-ink/80">{result.improvement_advice}</p>
          </div>
        )}
        {result.closing_advice && (
          <p class="tw:mt-3 tw:text-widget-ink/80">{result.closing_advice}</p>
        )}
        <BookingBlock />
      </div>
    );
  }

  return (
    <div class="tw:mt-4">
      {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
      <p class="tw:font-semibold tw:text-white">
        {result.opening_message || "Your best-fit universities:"}
      </p>
      <ul class="tw:mt-2 tw:space-y-3">
        {result.ranked_candidates.map((candidate) => (
          // rank is included so this can never collide even if the same
          // university somehow appears twice (backend dedupes this now,
          // but a duplicate React key silently breaks rendering rather
          // than erroring loudly -- not worth relying on the backend
          // invariant alone here)
          <CandidateCard
            key={`${candidate.master_university_id}-${candidate.rank}`}
            candidate={candidate}
          />
        ))}
      </ul>
      {result.closing_advice && (
        <p class="tw:mt-3 tw:text-widget-ink/80">{result.closing_advice}</p>
      )}
      <BookingBlock />
    </div>
  );
}
