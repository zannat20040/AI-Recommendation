import type { MatchResult } from "./api";

// Rendered below ClassificationResult in both flows' terminal "result"
// phase, once a POST /matching/search call has resolved (or failed --
// `error` is shown as a plain note, never sent to the hard error screen,
// since a Stage 2 hiccup shouldn't take away the Stage 1 result the
// student already earned).
export function MatchResults({
  loading,
  result,
  error,
}: {
  loading: boolean;
  result: MatchResult | null;
  error: string | null;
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
      <p class="tw:mt-4 tw:text-widget-ink/80">
        We couldn&apos;t fetch your matches right now. Your profile is saved --
        please check back shortly.
      </p>
    );
  }
  if (!result) return null;

  if (result.path === "no_match" || result.ranked_candidates.length === 0) {
    return (
      <p class="tw:mt-4 tw:text-widget-ink/80">
        {result.message ??
          "No strong match was found among current alumni or university records for this profile."}
      </p>
    );
  }

  return (
    <div class="tw:mt-4">
      <p class="tw:font-semibold tw:text-white">Your best-fit universities:</p>
      <ul class="tw:mt-2 tw:space-y-3">
        {result.ranked_candidates.map((candidate) => (
          <li
            key={candidate.master_university_id}
            class="tw:rounded-lg tw:border tw:border-widget-ink/15 tw:p-3"
          >
            <p class="tw:font-semibold tw:text-white">
              {candidate.rank}. {candidate.university_name}
            </p>
            {candidate.justification && (
              <p class="tw:mt-1 tw:text-widget-ink/80">{candidate.justification}</p>
            )}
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
