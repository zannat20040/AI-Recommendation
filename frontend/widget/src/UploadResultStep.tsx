import { type MatchResult, type StudentProfilePayload, type WidgetSubmissionResponse } from "./api";
import { ClassificationResult } from "./ClassificationResult";
import { MatchResults } from "./MatchResults";

export function UploadResultStep({
  result,
  matchResult,
  matchLoading,
  matchError,
  matchPayload,
  onRetry,
  onUnlocked,
  onBack,
}: {
  result: WidgetSubmissionResponse;
  matchResult: MatchResult | null;
  matchLoading: boolean;
  matchError: string | null;
  matchPayload: StudentProfilePayload | null;
  onRetry: () => void;
  onUnlocked: (result: MatchResult) => void;
  onBack: () => void;
}) {
  return (
    <>
      <div class="tw:flex tw:flex-col tw:items-center tw:gap-3 tw:text-center tw:py-[46px] tw:px-[22px]">
        <span class="tw:flex tw:h-[46px] tw:w-[46px] tw:items-center tw:justify-center tw:rounded-full tw:bg-[#ECF8F3] tw:text-widget-success">
          <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
        </span>
        <div class="tw:text-[18px] tw:font-bold tw:tracking-[-0.025em] tw:text-[#0C1730]">You're all set.</div>
        <p class="tw:max-w-[40ch] tw:text-[13.5px] tw:leading-[1.6] tw:text-widget-ink-muted tw:text-pretty">Your matches are ready — just wait a minitue to get the results.</p>
        <button type="button" onClick={onBack} class="tw:mt-[6px] tw:h-[38px] tw:rounded-lg tw:border tw:border-widget-border tw:bg-widget-surface tw:px-4 tw:text-[13px] tw:font-semibold tw:text-widget-ink-nav tw:hover:bg-[#F1F3F8] tw:hover:text-widget-ink">Back to start</button>
      </div>
      <div class="tw:rounded-2xl tw:bg-[#FBFCFE] tw:px-[18px] tw:py-3.5 tw:text-[13.5px] tw:text-widget-ink">
        <ClassificationResult result={result} />
        {result.status === "classified" && (
          <MatchResults
            loading={matchLoading}
            result={matchResult}
            error={matchError}
            onRetry={onRetry}
            submissionId={matchPayload?.submission_id}
            onUnlocked={onUnlocked}
          />
        )}
      </div>
    </>
  );
}
