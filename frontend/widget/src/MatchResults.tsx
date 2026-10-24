import type { MatchResult } from "./api";
import { CandidateCard } from "./CandidateCard";
import { RegistrationCta } from "./RegistrationCta";
import { ReportRequestPanel } from "./ReportRequestPanel";
import { SearchProgress, TypedText, useTypewriter } from "./streaming";

const NO_MATCH_FALLBACK_MESSAGE =
  "No strong match was found among current alumni or university records for this profile.";
const DETAILS_UNAVAILABLE = "Details unavailable for this match right now.";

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
//
// Waiting and arriving are both animated (streaming.tsx): while the search
// runs a rotating status line shows, and once the result lands its text is
// typed in segment by segment (opening, each university, closing). The
// content itself is unchanged -- only how it appears.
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
  const isMatchList = !!result && result.path !== "no_match" && result.ranked_candidates.length > 0;

  // Every piece of text that gets typed, in reading order. Hooks have to run
  // before the early returns below, so this is built for every state.
  const segments: string[] = !result
    ? []
    : isMatchList
      ? [
          result.opening_message || "Your best-fit universities:",
          ...result.ranked_candidates.map((c) => c.justification || DETAILS_UNAVAILABLE),
          result.closing_advice ?? "",
        ]
      : [
          result.opening_message ?? "",
          result.message ?? NO_MATCH_FALLBACK_MESSAGE,
          result.improvement_advice ?? "",
          result.closing_advice ?? "",
        ];
  const typing = useTypewriter(segments, loading || error ? null : result);

  if (loading) return <SearchProgress />;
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

  // a segment shows once the typing has reached it (or everything is done)
  const reached = (i: number) => typing.done || i <= typing.activeIndex;
  const typed = (i: number) => (
    <TypedText full={segments[i]} visible={typing.visible[i]} typing={typing.activeIndex === i} />
  );

  const reportPanel = submissionId ? (
    <ReportRequestPanel submissionId={submissionId} initialEmail={initialEmail} />
  ) : null;

  // while text is still arriving: a way to see it all at once; afterwards:
  // the call to action and the report request
  const footer = typing.done ? (
    <>
      <RegistrationCta />
      {reportPanel}
    </>
  ) : (
    <button
      type="button"
      onClick={typing.skip}
      class="tw:mt-3 tw:text-[12px] tw:font-semibold tw:text-widget-ink-subtle tw:underline tw:outline-none tw:hover:text-widget-ink"
    >
      Show all
    </button>
  );

  if (!isMatchList) {
    return (
      <div class="tw:mt-4">
        {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
        {result.opening_message && (
          <p class="tw:font-semibold tw:text-widget-ink">{typed(0)}</p>
        )}
        {reached(1) && <p class="tw:mt-1 tw:text-widget-ink-muted">{typed(1)}</p>}
        {/* Guidance, not a match -- visually distinct (accent border/label)
            from a ranked-match card so it's never mistaken for one. */}
        {result.improvement_advice && reached(2) && (
          <div class="tw:mt-3 tw:rounded-lg tw:border tw:border-widget-brand/30 tw:bg-widget-brand/5 tw:p-3">
            <p class="tw:text-[11px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-brand">
              Advisor note
            </p>
            <p class="tw:mt-1 tw:text-widget-ink-muted">{typed(2)}</p>
          </div>
        )}
        {result.closing_advice && reached(3) && (
          <p class="tw:mt-3 tw:text-widget-ink-muted">{typed(3)}</p>
        )}
        {footer}
      </div>
    );
  }

  const closingIndex = result.ranked_candidates.length + 1;
  return (
    <div class="tw:mt-4">
      {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
      <p class="tw:font-semibold tw:text-widget-ink">{typed(0)}</p>
      <ul class="tw:m-0 tw:mt-2 tw:list-none tw:space-y-3 tw:p-0">
        {result.ranked_candidates.map(
          (candidate, i) =>
            reached(i + 1) && (
              // rank is included so this can never collide even if the same
              // university somehow appears twice (backend dedupes this now,
              // but a duplicate React key silently breaks rendering rather
              // than erroring loudly -- not worth relying on the backend
              // invariant alone here)
              <CandidateCard
                key={`${candidate.master_university_id}-${candidate.rank}`}
                candidate={candidate}
                justificationNode={typed(i + 1)}
                hideApply={!typing.done && typing.activeIndex <= i + 1}
              />
            ),
        )}
      </ul>
      {result.closing_advice && reached(closingIndex) && (
        <p class="tw:mt-3 tw:text-widget-ink-muted">{typed(closingIndex)}</p>
      )}
      {footer}
    </div>
  );
}
