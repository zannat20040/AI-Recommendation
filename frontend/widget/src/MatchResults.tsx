import type { MatchResult } from "./api";
import { CandidateCard } from "./CandidateCard";
import { RegistrationCta } from "./RegistrationCta";
import { ReportRequestPanel } from "./ReportRequestPanel";

// Complementary to Stage 1's own regex-based gibberish check (widget.py's
// _looks_like_gibberish, roadmap.md §9.17): a gentle notice, not an error --
// the student's real result still renders below it. Rendered above
// opening_message in both branches below since data_quality_note is sourced
// from the SAME reasoning call that also produces opening_message/closing_advice.
function DataQualityNote({ note }: { note: string }) {
  return (
    <div class="tw:mb-3 tw:rounded-lg tw:border tw:border-widget-ink/20 tw:bg-widget-ink/5 tw:p-3">
      <p class="tw:text-widget-ink-muted">{note}</p>
    </div>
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
//
// 2026-10: every real candidate always shows here now (no OTP lock, no
// hidden/ghost candidates) at a SHALLOW reasoning depth the backend itself
// already picked (select_depth) -- ReportRequestPanel offers the full-depth
// PDF report by email instead of an in-page unlock.
export function MatchResults({
  loading,
  result,
  error,
  onRetry,
  submissionId,
  initialEmail,
}: {
  loading: boolean;
  result: MatchResult | null;
  error: string | null;
  onRetry: () => void;
  // null/undefined whenever there's no real submission to attach a report
  // request to -- ReportRequestPanel only renders when present.
  submissionId?: string | null;
  // The email already collected in the contact step, if any -- pre-fills
  // ReportRequestPanel's field so the student doesn't retype it.
  initialEmail?: string;
}) {
  if (loading) {
    return (
      <p class="tw:mt-4 tw:font-semibold tw:text-widget-ink">
        Finding your best-fit universities…
      </p>
    );
  }
  if (error) {
    return (
      <div class="tw:mt-4">
        <p class="tw:text-widget-ink-muted">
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

  const reportPanel = submissionId ? (
    <ReportRequestPanel submissionId={submissionId} initialEmail={initialEmail} />
  ) : null;

  if (result.path === "no_match" || result.ranked_candidates.length === 0) {
    return (
      <div class="tw:mt-4">
        {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
        {result.opening_message && (
          <p class="tw:font-semibold tw:text-widget-ink">{result.opening_message}</p>
        )}
        <p class="tw:mt-1 tw:text-widget-ink-muted">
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
            <p class="tw:mt-1 tw:text-widget-ink-muted">{result.improvement_advice}</p>
          </div>
        )}
        {result.closing_advice && (
          <p class="tw:mt-3 tw:text-widget-ink-muted">{result.closing_advice}</p>
        )}
        <RegistrationCta />
        {reportPanel}
      </div>
    );
  }

  return (
    <div class="tw:mt-4">
      {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
      <p class="tw:font-semibold tw:text-widget-ink">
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
        <p class="tw:mt-3 tw:text-widget-ink-muted">{result.closing_advice}</p>
      )}
      <RegistrationCta />
      {reportPanel}
    </div>
  );
}
