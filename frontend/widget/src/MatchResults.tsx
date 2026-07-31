import type { MatchResult } from "./api";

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
        <p class="tw:text-widget-ink/80">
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
      </div>
    );
  }

  return (
    <div class="tw:mt-4">
      <p class="tw:font-semibold tw:text-white">Your best-fit universities:</p>
      <ul class="tw:mt-2 tw:space-y-3">
        {result.ranked_candidates.map((candidate) => (
          <li
            // rank is included so this can never collide even if the same
            // university somehow appears twice (backend dedupes this now,
            // but a duplicate React key silently breaks rendering rather
            // than erroring loudly -- not worth relying on the backend
            // invariant alone here)
            key={`${candidate.master_university_id}-${candidate.rank}`}
            class="tw:rounded-lg tw:border tw:border-widget-ink/15 tw:p-3"
          >
            <p class="tw:font-semibold tw:text-white">
              {candidate.rank}. {candidate.university_name}
            </p>
            <p class="tw:mt-1 tw:whitespace-pre-line tw:text-widget-ink/80">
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
        ))}
      </ul>
    </div>
  );
}
