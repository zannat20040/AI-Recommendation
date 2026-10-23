import { type MatchResult, type StudentProfilePayload, type WidgetSubmissionResponse } from "./api";
import { BotAvatar, TypingIndicator } from "./ChatAvatar";
import { ChatMessageBubble, type Message } from "./ChatMessageBubble";
import { ClassificationResult } from "./ClassificationResult";
import { MatchResults } from "./MatchResults";
import { PillRadioGroup, type PillOption } from "./PillRadioGroup";
import type { Phase } from "./ChatFlow";
import type { Step } from "./steps";

export function ChatTranscript({
  messages,
  phase,
  result,
  matchResult,
  matchLoading,
  matchError,
  matchPayload,
  onRetry,
  onRestart,
  step,
  onYesNo,
  onSelect,
  bottomRef,
}: {
  messages: Message[];
  phase: Phase;
  result: WidgetSubmissionResponse | null;
  matchResult: MatchResult | null;
  matchLoading: boolean;
  matchError: string | null;
  matchPayload: StudentProfilePayload | null;
  onRetry: () => void;
  onRestart: () => void;
  step: Step;
  onYesNo: (value: boolean) => void;
  onSelect: (value: string, label: string) => void;
  bottomRef: { current: HTMLDivElement | null };
}) {
  return (
    <div role="log" aria-live="polite" aria-relevant="additions" class="tw:flex tw:min-h-0 tw:min-w-0 tw:flex-1 tw:flex-col tw:gap-3 tw:overflow-y-auto tw:px-[18px] tw:py-4">
      {messages.map((m, i) => (
        <ChatMessageBubble key={i} message={m} />
      ))}
      {phase === "submitting" && <TypingIndicator />}
      {phase === "result" && result && (
        <div class="tw:flex tw:max-w-[92%] tw:items-end tw:gap-2">
          <BotAvatar />
          <div class="tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-3 tw:text-[13.5px] tw:text-widget-ink tw:break-words">
            <ClassificationResult result={result} />
            {result.status === "incomplete" && (
              // Real dead-end otherwise: this is a terminal phase (nothing
              // else in ChatFlow transitions out of it), and the only other
              // escape is the header's own small "Back" button -- easy to
              // miss, and it leaves the chat entirely rather than offering a
              // direct next step right where the problem is shown. Same
              // "Back to start" convention UploadResultStep.tsx already uses
              // for its own incomplete-classification case.
              <button
                type="button"
                onClick={onRestart}
                class="tw:mt-3 tw:rounded-lg tw:border tw:border-widget-brand/40 tw:px-4 tw:py-2 tw:text-[13px] tw:font-bold tw:text-widget-brand-tint tw:outline-none tw:hover:bg-widget-brand/10"
              >
                Start over
              </button>
            )}
            {result.status === "classified" && (
              <MatchResults
                loading={matchLoading}
                result={matchResult}
                error={matchError}
                onRetry={onRetry}
                submissionId={matchPayload?.submission_id}
                initialEmail={matchPayload?.email}
              />
            )}
          </div>
        </div>
      )}
      {phase === "chatting" && step.kind === "yesno" && (
        <div class="tw:ml-8.5">
          <PillRadioGroup
            ariaLabel={step.prompt}
            options={[
              { value: "yes", label: "Yes", dotColor: "#0D9488" },
              { value: "no", label: "No", dotColor: "#E11D48" },
            ]}
            onSelect={(opt) => onYesNo(opt.value === "yes")}
          />
        </div>
      )}
      {phase === "chatting" && step.kind === "select" && (
        <div class="tw:ml-8.5">
          <PillRadioGroup
            ariaLabel={step.prompt}
            options={step.options as PillOption[]}
            onSelect={(opt) => onSelect(opt.value, opt.label)}
          />
        </div>
      )}
      <div ref={bottomRef} />
    </div>
  );
}
