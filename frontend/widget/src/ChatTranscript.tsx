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
  onUnlocked,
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
  onUnlocked: (result: MatchResult) => void;
  step: Step;
  onYesNo: (value: boolean) => void;
  onSelect: (value: string, label: string) => void;
  bottomRef: { current: HTMLDivElement | null };
}) {
  return (
    <div role="log" aria-live="polite" aria-relevant="additions" class="tw:flex tw:min-h-0 tw:flex-1 tw:flex-col tw:gap-3 tw:overflow-y-auto tw:px-[18px] tw:py-4">
      {messages.map((m, i) => (
        <ChatMessageBubble key={i} message={m} />
      ))}
      {phase === "submitting" && <TypingIndicator />}
      {phase === "result" && result && (
        <div class="tw:flex tw:max-w-[92%] tw:items-end tw:gap-2">
          <BotAvatar />
          <div class="tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-3 tw:text-[13.5px] tw:text-widget-ink tw:break-words">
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
