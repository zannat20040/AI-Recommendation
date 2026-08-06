import { useEffect, useRef, useState } from "preact/hooks";
import {
  searchMatchesWithRetry,
  submitProfile,
  type MatchResult,
  type StudentProfilePayload,
  type WidgetSubmissionResponse,
} from "./api";
import { ClassificationResult } from "./ClassificationResult";
import { isoFromCountryName, validateCountryList, validateSingleCountry } from "./countries";
import { MatchResults } from "./MatchResults";
import { PhoneCountrySelect } from "./PhoneCountrySelect";
import { PHONE_COUNTRIES } from "./phoneCountries";
import { PillRadioGroup, type PillOption } from "./PillRadioGroup";
import { TagChipInput } from "./TagChipInput";
import {
  buildPayload,
  FIRST_STEP,
  getNumberStepAttr,
  nextStepId,
  resolveNumberBound,
  STEPS,
  type Answers,
  type StepId,
} from "./steps";
import { WidgetShell } from "./WidgetShell";

type Message = { from: "bot" | "user"; text: string; skipped?: boolean; isError?: boolean };
type Phase = "chatting" | "submitting" | "result" | "error";

// Pure display-only progress estimate -- derived from the step sequence
// already declared in steps.ts (its property order IS the canonical
// question order), never read by or fed into any validation/submission
// logic. Branches mean not everyone visits every step, so this is a rough
// "sense of progress," not an exact count -- intentionally, since an exact
// step-N-of-M would be misleading given the flow branches.
const STEP_ORDER = Object.keys(STEPS) as StepId[];
function progressFraction(stepId: StepId): number {
  const index = STEP_ORDER.indexOf(stepId);
  return index / (STEP_ORDER.length - 1);
}
function progressLabel(stepId: StepId): string {
  return `Step ${STEP_ORDER.indexOf(stepId) + 1} of ${STEP_ORDER.length}`;
}

function BotAvatar() {
  return (
    <span class="tw:flex tw:h-[26px] tw:w-[26px] tw:shrink-0 tw:items-center tw:justify-center tw:rounded-full tw:bg-[#EEF2FB] tw:text-[11px] tw:font-bold tw:text-widget-primary">
      S
    </span>
  );
}

function TypingIndicator() {
  return (
    <div class="tw:flex tw:items-end tw:gap-[9px]">
      <BotAvatar />
      <div class="tw:flex tw:gap-[5px] tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-[13px]">
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:150ms]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:300ms]" />
      </div>
    </div>
  );
}

export function ChatFlow({ onBack }: { onBack: () => void }) {
  const [stepId, setStepId] = useState<StepId>(FIRST_STEP);
  const [answers, setAnswers] = useState<Answers>({});
  const [messages, setMessages] = useState<Message[]>([
    { from: "bot", text: STEPS[FIRST_STEP].prompt },
  ]);
  const [inputValue, setInputValue] = useState("");
  const [tagChips, setTagChips] = useState<string[]>([]);
  const [emailValue, setEmailValue] = useState("");
  const [phoneValue, setPhoneValue] = useState("");
  // Auto-selected from current_residence_country the moment contact_info is
  // reached (see advance() below) -- null means either no residence country
  // was given (that step is optional) or it didn't resolve to a real ISO
  // country, so the student must pick one manually before the contact form
  // can be submitted (handleContactSubmit's own required-selection check).
  const [phoneCountry, setPhoneCountry] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>("chatting");
  const [inputError, setInputError] = useState<string | null>(null);
  const [result, setResult] = useState<WidgetSubmissionResponse | null>(null);
  const [matchResult, setMatchResult] = useState<MatchResult | null>(null);
  const [matchLoading, setMatchLoading] = useState(false);
  const [matchError, setMatchError] = useState<string | null>(null);
  // Kept so the "Try again" button (MatchResults.tsx) can re-run the exact
  // same search after searchMatchesWithRetry's own automatic retry also
  // fails -- never re-collected from the student, since they already
  // provided it once.
  const [matchPayload, setMatchPayload] = useState<StudentProfilePayload | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const step = STEPS[stepId];

  // Keeps the newest message/typing-indicator/inline choice in view without
  // the student ever needing to scroll manually -- re-runs on every state
  // change that can add content to the scrollable list below (a new
  // message, the typing indicator appearing, or the yes/no & select pill
  // groups mounting for the current step).
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, phase, stepId]);

  async function runMatchSearch(payload: StudentProfilePayload) {
    setMatchPayload(payload);
    setMatchLoading(true);
    setMatchError(null);
    try {
      setMatchResult(await searchMatchesWithRetry(payload));
    } catch (exc) {
      console.error("matching search failed after retry:", exc);
      setMatchError("failed");
    } finally {
      setMatchLoading(false);
    }
  }

  function advance(displayText: string, patch: Answers) {
    const merged = { ...answers, ...patch };
    setAnswers(merged);
    setInputValue("");
    setTagChips([]);
    setEmailValue("");
    setPhoneValue("");
    setInputError(null);

    // Every skip path in this file (handleSkip, an empty-optional text/number
    // submit, handleTagsContinue with no chips) converges on this exact
    // literal, so sniffing it here is as reliable as threading a dedicated
    // flag through every call site and dims the bubble to match the
    // reference design's "skipped" bubble style.
    const skipped = displayText === "(skipped)";
    const next = nextStepId(stepId, merged);
    // Auto-select the phone dial code from current_residence_country the
    // moment this step is actually reached (not earlier -- that answer isn't
    // final until this transition) -- still fully overridable via
    // PhoneCountrySelect itself, this only sets the initial value.
    if (next === "contact_info") {
      setPhoneCountry(isoFromCountryName(merged.current_residence_country));
    }
    if (next === "submit") {
      setMessages((prev) => [...prev, { from: "user", text: displayText, skipped }]);
      setPhase("submitting");
      void doSubmit(merged);
      return;
    }
    setMessages((prev) => [
      ...prev,
      { from: "user", text: displayText, skipped },
      { from: "bot", text: STEPS[next].prompt },
    ]);
    setStepId(next);
  }

  async function doSubmit(finalAnswers: Answers) {
    try {
      const payload = buildPayload(finalAnswers);
      const response = await submitProfile(payload);
      setResult(response);
      setPhase("result");
      if (response.status === "classified") {
        await runMatchSearch({ ...payload, submission_id: response.submission_id });
      }
    } catch (exc) {
      // Plain language only, per the audience/language rules -- the raw
      // exception (HTTP status + backend body) is still logged for anyone
      // debugging this later, just never shown to a student. Rendered as a
      // normal bot bubble (isError just recolors it) rather than a separate
      // banner component -- same avatar, same shape, matching how the
      // reference itself renders an inline error: as a bot message with a
      // red tint, not a distinct element.
      console.error("submit-profile failed:", exc);
      setMessages((prev) => [
        ...prev,
        { from: "bot", text: "Something went wrong on our end. Please try again in a moment.", isError: true },
      ]);
      setPhase("error");
    }
  }

  function handleTextSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "text") return;
    const trimmed = inputValue.trim();
    if (!step.optional && !trimmed) {
      // grade_descriptor is only ever reached after hasNumericGrade was
      // answered "No" (see steps.ts's nextStepId) -- the pair is jointly
      // required, so it gets a more specific inline message than the
      // generic one, same "block in place, don't advance" shape as the
      // cgpa/english_test_score range checks below.
      setInputError(
        stepId === "grade_descriptor"
          ? "Please enter a grade or class received — this is required since you didn't provide a numeric CGPA/GPA."
          : "This is required.",
      );
      return;
    }
    // Mirrors the backend's check_minimum_threshold() letter rule --
    // catches garbage (all-digit/symbol input) immediately rather than
    // only after the whole flow is submitted. \p{L} matches a letter in
    // any script, not just A-Z.
    if (trimmed && !step.skipLetterCheck && !/\p{L}/u.test(trimmed)) {
      setInputError("Please include at least one letter.");
      return;
    }
    // nationality/current_residence_country only -- same validateCountryList
    // lookup the tags/chip fields already use, just single-value.
    if (trimmed && step.validateCountry) {
      const result = validateSingleCountry(trimmed);
      if (!result.ok) {
        setInputError(`We couldn't recognize "${result.invalidToken}" as a country. Try a full country name.`);
        return;
      }
      advance(result.name, step.commit(result.name, answers));
      return;
    }
    advance(trimmed || "(skipped)", step.commit(trimmed, answers));
  }

  function handleNumberSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "number") return;
    if (inputValue.trim() === "") {
      // Leaving an optional number blank and hitting Send/Enter is the
      // first thing most people try -- it should behave exactly like the
      // Skip button, not demand a number.
      if (step.optional) {
        handleSkip();
        return;
      }
      setInputError("Please enter a number.");
      return;
    }
    const num = Number(inputValue);
    if (Number.isNaN(num)) {
      setInputError("Please enter a number.");
      return;
    }
    // resolved rather than read directly -- english_test_score's bounds
    // depend on which test_type was picked in the previous step, not a
    // fixed number like cgpa's or budget's
    const minBound = resolveNumberBound(step.min, answers);
    const maxBound = resolveNumberBound(step.max, answers);
    if (minBound !== undefined && num < minBound) {
      setInputError(`Must be at least ${minBound}.`);
      return;
    }
    if (maxBound !== undefined && num > maxBound) {
      setInputError(`Must be at most ${maxBound}.`);
      return;
    }
    if (stepId === "cgpa" && answers.cgpa_scale !== undefined) {
      // Mirrors the backend's own check_minimum_threshold() range check --
      // catching it here, immediately, instead of only after the whole
      // flow is submitted (matching how the decimal-step fix already
      // gives immediate feedback rather than a late rejection).
      if (num < 0 || num > answers.cgpa_scale) {
        setInputError(`${num} is out of range for a ${answers.cgpa_scale} scale.`);
        return;
      }
    }
    advance(String(num), step.commit(num, answers));
  }

  function handleSkip() {
    if (step.kind === "text") {
      advance("(skipped)", step.commit("", answers));
    } else if (step.kind === "number") {
      advance("(skipped)", step.skip ? step.skip(answers) : step.commit(0, answers));
    } else if (step.kind === "tags") {
      advance("(skipped)", step.commit([], answers));
    }
  }

  function handleYesNo(value: boolean) {
    if (step.kind !== "yesno") return;
    advance(value ? "Yes" : "No", step.commit(value, answers));
  }

  function handleSelect(value: string, label: string) {
    if (step.kind !== "select") return;
    advance(label, step.commit(value, answers));
  }

  // Same validateCountryList rule as before, just checked one token at a
  // time as chips are added instead of once against a whole comma-joined
  // string -- the validation RULE is unchanged, only when it runs.
  function handleTagAdd(rawToken: string) {
    const result = validateCountryList(rawToken);
    if (!result.ok) {
      const quoted = result.invalidTokens.map((t) => `"${t}"`).join(", ");
      setInputError(`We couldn't recognize ${quoted} as a country. Try a full country name.`);
      return;
    }
    setInputError(null);
    setTagChips((prev) => [...prev, ...result.names]);
  }

  function handleTagRemove(index: number) {
    setTagChips((prev) => prev.filter((_, i) => i !== index));
  }

  function handleTagsContinue(event: Event) {
    event.preventDefault();
    if (step.kind !== "tags") return;
    advance(tagChips.length > 0 ? tagChips.join(", ") : "(skipped)", step.commit(tagChips, answers));
  }

  function handleContactSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "contact") return;
    const email = emailValue.trim();
    const rawPhone = phoneValue.trim();
    // Lightweight sanity checks -- the backend (EmailStr + a phone
    // field_validator) is the real source of truth; this just avoids an
    // obviously-wrong round trip before advancing.
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setInputError("Please enter a valid email address.");
      return;
    }
    // Required regardless of whether current_residence_country auto-selected
    // one -- a student who skipped that step (it's optional) always lands
    // here with phoneCountry still null, and must actively pick one.
    const country = PHONE_COUNTRIES.find((c) => c.iso2 === phoneCountry);
    if (!country) {
      setInputError("Please select your phone's country code.");
      return;
    }
    if (/[a-zA-Z]/.test(rawPhone) || rawPhone.replace(/\D/g, "").length < 7) {
      setInputError("Please enter a valid phone number (at least 7 digits, no letters).");
      return;
    }
    const phone = `+${country.dialCode} ${rawPhone}`;
    advance(`${email}, ${phone}`, step.commit(email, phone, answers));
  }

  const progress = progressFraction(stepId);
  // Skip has only ever applied to these free-entry kinds (tags is always
  // skippable; text/number only when the step itself is optional) -- yesno/
  // select never had a Skip path, they're a forced choice.
  const showSkip = step.kind === "tags" || ((step.kind === "text" || step.kind === "number") && step.optional);

  return (
    <WidgetShell onBack={onBack} title="Quick chat" subtitle="Answer in your own words — skip anything you're unsure of">
      {phase === "chatting" && (
        <div class="tw:flex tw:shrink-0 tw:items-center tw:gap-3 tw:px-[18px] tw:py-[12px] tw:border-b tw:border-widget-border-subtle">
          <div
            class="tw:h-[6px] tw:flex-1 tw:overflow-hidden tw:rounded-full tw:bg-widget-border-subtle"
            role="progressbar"
            aria-label="Progress through the questions"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress * 100)}
          >
            <div
              class="tw:h-full tw:rounded-full tw:bg-widget-primary tw:transition-[width] tw:duration-300"
              style={{ width: `${Math.max(progress * 100, 4)}%` }}
            />
          </div>
          <span class="tw:shrink-0 tw:text-[11.5px] tw:font-semibold tw:text-widget-ink-muted tw:whitespace-nowrap">
            {progressLabel(stepId)}
          </span>
        </div>
      )}

      <div class="tw:flex tw:min-h-0 tw:flex-1 tw:flex-col tw:gap-3 tw:overflow-y-auto tw:px-[18px] tw:py-4">
        {messages.map((m, i) => (
          <div key={i} class={`tw:flex tw:flex-col tw:gap-1 ${m.from === "bot" ? "tw:items-start" : "tw:items-end"}`}>
            <div class="tw:flex tw:max-w-[86%] tw:items-end tw:gap-2">
              {m.from === "bot" && <BotAvatar />}
              <div
                class={
                  m.from === "bot"
                    ? m.isError
                      ? "tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-widget-error-bg tw:border tw:border-widget-error/30 tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-widget-error-tint"
                      : "tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-[#2B3B57]"
                    : m.skipped
                      ? "tw:min-w-0 tw:rounded-[12px] tw:rounded-br-[4px] tw:border tw:border-widget-border tw:bg-widget-surface tw:px-[14px] tw:py-2 tw:text-[12.5px] tw:font-semibold tw:italic tw:text-widget-ink-subtle"
                      : "tw:min-w-0 tw:rounded-[12px] tw:rounded-br-[4px] tw:bg-widget-primary tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-white"
                }
              >
                {m.text}
              </div>
            </div>
          </div>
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
                  onRetry={() => matchPayload && void runMatchSearch(matchPayload)}
                  submissionId={matchPayload?.submission_id}
                  onUnlocked={setMatchResult}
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
              onSelect={(opt) => handleYesNo(opt.value === "yes")}
            />
          </div>
        )}
        {phase === "chatting" && step.kind === "select" && (
          <div class="tw:ml-8.5">
            <PillRadioGroup
              ariaLabel={step.prompt}
              options={step.options as PillOption[]}
              onSelect={(opt) => handleSelect(opt.value, opt.label)}
            />
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {phase === "chatting" && (
        <div class="tw:flex tw:shrink-0 tw:flex-col tw:gap-2 tw:border-t tw:border-widget-border-subtle tw:px-[18px] tw:py-[14px]">
          {step.kind === "text" && (
            <form onSubmit={handleTextSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
              <input
                autofocus
                maxLength={step.maxLength}
                value={inputValue}
                onInput={(e) => setInputValue((e.target as HTMLInputElement).value)}
                placeholder="Type your answer..."
                class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
              />
              {showSkip && <SkipButton onClick={handleSkip} />}
              <SendButton />
            </form>
          )}

          {step.kind === "number" && (
            <form onSubmit={handleNumberSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
              <input
                autofocus
                type="number"
                step={getNumberStepAttr(stepId, answers)}
                value={inputValue}
                onInput={(e) => setInputValue((e.target as HTMLInputElement).value)}
                placeholder="Type a number..."
                class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
              />
              {showSkip && <SkipButton onClick={handleSkip} />}
              <SendButton />
            </form>
          )}

          {step.kind === "tags" && (
            <form onSubmit={handleTagsContinue} class="tw:flex tw:flex-wrap tw:items-start tw:gap-2">
              <TagChipInput
                chips={tagChips}
                onAdd={handleTagAdd}
                onRemove={handleTagRemove}
                placeholder="Type a country and press Enter..."
                ariaLabel={step.prompt}
              />
              {showSkip && <SkipButton onClick={handleSkip} />}
              <SendButton />
            </form>
          )}

          {step.kind === "contact" && (
            <form onSubmit={handleContactSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
              <input
                autofocus
                type="email"
                value={emailValue}
                onInput={(e) => setEmailValue((e.target as HTMLInputElement).value)}
                placeholder="Email address"
                class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
              />
              <div class="tw:flex tw:min-w-0 tw:flex-1 tw:gap-2">
                <PhoneCountrySelect value={phoneCountry} onChange={(c) => setPhoneCountry(c.iso2)} />
                <input
                  type="tel"
                  value={phoneValue}
                  onInput={(e) => setPhoneValue((e.target as HTMLInputElement).value)}
                  placeholder="Phone number"
                  class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
                />
              </div>
              <SendButton />
            </form>
          )}

          {inputError && <p class="tw:text-xs tw:font-semibold tw:text-widget-error">{inputError}</p>}
        </div>
      )}
    </WidgetShell>
  );
}

function SendButton({ label = "Send" }: { label?: string }) {
  return (
    <button
      type="submit"
      class="tw:flex tw:shrink-0 tw:items-center tw:gap-[7px] tw:whitespace-nowrap tw:rounded-lg tw:bg-widget-navy-deep tw:px-[17px] tw:h-10 tw:text-[13px] tw:font-semibold tw:text-white tw:outline-none tw:hover:bg-widget-primary tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary"
    >
      {label}
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" class="tw:h-[14px] tw:w-[14px]" aria-hidden="true"><path d="M5 12h14" stroke-linecap="round" stroke-linejoin="round" /><path d="m13 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
    </button>
  );
}

function SkipButton({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      class="tw:flex tw:shrink-0 tw:items-center tw:gap-1 tw:whitespace-nowrap tw:rounded-lg tw:border tw:border-dashed tw:border-[#D3D9E5] tw:bg-widget-surface tw:h-10 tw:px-[14px] tw:text-[12.5px] tw:font-semibold tw:text-widget-ink-faint tw:outline-none tw:hover:bg-[#F1F3F8] tw:hover:text-widget-ink tw:hover:border-[#B9C2D2]"
    >
      Skip
    </button>
  );
}
