import { useLayoutEffect, useState } from "preact/hooks";
import { SendButton, SkipButton } from "./ChatButtons";
import { PhoneCountrySelect } from "./PhoneCountrySelect";
import { TagChipInput } from "./TagChipInput";
import { getNumberStepAttr, type Answers, type Step, type StepId } from "./steps";

// Matches Tailwind's default `sm:` breakpoint (640px) -- decided in JS, not
// a `sm:` CSS class (2026-10 real fix, same root cause as App.tsx's own
// TWO_COL_BREAKPOINT_PX): Tailwind v4's `sm:` compiles to the modern
// `@media (width >= 40rem)` range syntax, confirmed live (DevTools Styles
// panel) to read as active/matching well below 640px in this environment.
const WIDE_BREAKPOINT_PX = 640;

export function ChatInputFooter({
  step,
  stepId,
  answers,
  inputValue,
  onInputChange,
  showSkip,
  onSkip,
  onTextSubmit,
  onNumberSubmit,
  tagChips,
  onTagAdd,
  onTagRemove,
  onTagsContinue,
  emailValue,
  onEmailChange,
  phoneValue,
  onPhoneChange,
  phoneCountry,
  onPhoneCountryChange,
  onContactSubmit,
  inputError,
}: {
  step: Step;
  stepId: StepId;
  answers: Answers;
  inputValue: string;
  onInputChange: (value: string) => void;
  showSkip: boolean | undefined;
  onSkip: () => void;
  onTextSubmit: (event: Event) => void;
  onNumberSubmit: (event: Event) => void;
  tagChips: string[];
  onTagAdd: (token: string) => void;
  onTagRemove: (index: number) => void;
  onTagsContinue: (event: Event) => void;
  emailValue: string;
  onEmailChange: (value: string) => void;
  phoneValue: string;
  onPhoneChange: (value: string) => void;
  phoneCountry: string | null;
  onPhoneCountryChange: (iso2: string) => void;
  onContactSubmit: (event: Event) => void;
  inputError: string | null;
}) {
  const [wide, setWide] = useState(false);
  useLayoutEffect(() => {
    function sync() {
      setWide(window.innerWidth >= WIDE_BREAKPOINT_PX);
    }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  return (
    <div class="tw:flex tw:min-w-0 tw:shrink-0 tw:flex-col tw:gap-2 tw:border-t tw:border-widget-border-subtle tw:px-[18px] tw:py-[14px]">
      {step.kind === "text" && (
        <form onSubmit={onTextSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
          <input
            autofocus
            maxLength={step.maxLength}
            value={inputValue}
            onInput={(e) => onInputChange((e.target as HTMLInputElement).value)}
            placeholder="Type your answer..."
            aria-label={step.prompt}
            class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
          />
          {showSkip && <SkipButton onClick={onSkip} />}
          <SendButton />
        </form>
      )}

      {step.kind === "number" && (
        <form onSubmit={onNumberSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
          <input
            autofocus
            type="number"
            step={getNumberStepAttr(stepId, answers)}
            value={inputValue}
            onInput={(e) => onInputChange((e.target as HTMLInputElement).value)}
            placeholder="Type a number..."
            aria-label={step.prompt}
            class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
          />
          {showSkip && <SkipButton onClick={onSkip} />}
          <SendButton />
        </form>
      )}

      {step.kind === "tags" && (
        <form onSubmit={onTagsContinue} class="tw:flex tw:flex-wrap tw:items-start tw:gap-2">
          {/* Its own full-width row below the wide breakpoint (2026-10 real
              fix, same pattern as the contact step's phone-group): chips +
              Skip + Send fighting for one row left the chip input squeezed
              down to its own min-w-[100px] floor, cramped and cutting off
              typed text. */}
          <div class={wide ? "tw:min-w-0 tw:flex-1" : "tw:w-full"}>
            <TagChipInput
              chips={tagChips}
              onAdd={onTagAdd}
              onRemove={onTagRemove}
              placeholder="Type a country and press Enter..."
              ariaLabel={step.prompt}
            />
          </div>
          {showSkip && <SkipButton onClick={onSkip} />}
          <SendButton />
        </form>
      )}

      {step.kind === "contact" && (
        <form onSubmit={onContactSubmit} class="tw:flex tw:flex-wrap tw:gap-2">
          <input
            autofocus
            type="email"
            value={emailValue}
            onInput={(e) => onEmailChange((e.target as HTMLInputElement).value)}
            placeholder="Email address"
            aria-label="Email address"
            class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
          />
          {/* flex-wrap + basis-full (2026-10 real fix): at a genuinely tiny
              width the country-code button alone can exceed what's left
              after the email field above already wrapped onto its own
              line -- letting phone number drop to its own line below the
              code button, instead of both being forced into one
              unbreakable row, keeps every control fully usable instead of
              squeezed. basis-full keeps this pair together as its own
              row within the outer form's own flex-wrap, consistent with
              email getting a full row of its own. */}
          <div class={`tw:flex tw:min-w-0 tw:flex-wrap tw:gap-2 ${wide ? "tw:w-auto tw:flex-1" : "tw:w-full"}`}>
            <PhoneCountrySelect value={phoneCountry} onChange={(c) => onPhoneCountryChange(c.iso2)} />
            <input
              type="tel"
              value={phoneValue}
              onInput={(e) => onPhoneChange((e.target as HTMLInputElement).value)}
              placeholder="Phone number"
              aria-label="Phone number"
              class="tw:min-w-0 tw:flex-1 tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface"
            />
          </div>
          <SendButton />
        </form>
      )}

      {inputError && <p class="tw:text-xs tw:font-semibold tw:text-widget-error">{inputError}</p>}
    </div>
  );
}
