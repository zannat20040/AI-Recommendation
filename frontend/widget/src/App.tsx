import { useState } from "preact/hooks";
import { submitProfile, type WidgetSubmissionResponse } from "./api";
import { validateCountryList } from "./countries";
import {
  buildPayload,
  FIRST_STEP,
  getNumberStepAttr,
  nextStepId,
  STEPS,
  type Answers,
  type StepId,
} from "./steps";

type Message = { from: "bot" | "user"; text: string };
type Phase = "chatting" | "submitting" | "result" | "error";

const CATEGORY_BLURBS: Record<string, (r: WidgetSubmissionResponse) => string> = {
  A: () => "Your profile is complete -- we'll search for the best-matching universities directly.",
  B: (r) => {
    switch (r.category_b?.resolution) {
      case "waived":
        return "Your English requirement is waived, based on your previous education.";
      case "moi_accepted":
        return "Your Medium of Instruction letter will be used to satisfy the English requirement.";
      default:
        return "We'll look for programs offering a conditional admission pathway while you arrange an English test.";
    }
  },
  C: (r) => {
    const c = r.category_c;
    const missingBudget = c?.missing_budget ?? false;
    const missingCountry = c?.missing_country ?? false;
    const budget = c?.provided_budget_annual_gbp;
    const budgetText = budget != null ? `£${budget.toLocaleString()}/year` : "your budget";
    const countriesText = (c?.provided_countries ?? []).join(", ");

    if (missingBudget && missingCountry) {
      return (
        "We don't have a fixed budget or country preference from you, so we'll check " +
        "across all tuition brackets (high, moderate, and low/no-tuition) and destinations."
      );
    }
    if (missingBudget) {
      return (
        `We've noted your interest in ${countriesText} -- we'll check across all ` +
        "tuition brackets (high, moderate, and low/no-tuition) there, since we don't " +
        "have a fixed budget from you."
      );
    }
    if (missingCountry) {
      return (
        `We've noted your budget of ${budgetText} -- we'll check across all ` +
        "destinations within that range, since we don't have a country preference from you."
      );
    }
    // unreachable in practice: category_c.applies implies at least one is missing
    return "We'll check across all tuition brackets and destinations.";
  },
  D: (r) =>
    `We noted a previous visa rejection for: ${r.category_d?.negative_filter_countries.join(", ")} -- we'll exclude those destinations from your matches.`,
};

export function App() {
  const [stepId, setStepId] = useState<StepId>(FIRST_STEP);
  const [answers, setAnswers] = useState<Answers>({});
  const [messages, setMessages] = useState<Message[]>([
    { from: "bot", text: STEPS[FIRST_STEP].prompt },
  ]);
  const [inputValue, setInputValue] = useState("");
  const [tagDraft, setTagDraft] = useState("");
  const [emailValue, setEmailValue] = useState("");
  const [phoneValue, setPhoneValue] = useState("");
  const [phase, setPhase] = useState<Phase>("chatting");
  const [inputError, setInputError] = useState<string | null>(null);
  const [result, setResult] = useState<WidgetSubmissionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const step = STEPS[stepId];

  function advance(displayText: string, patch: Answers) {
    const merged = { ...answers, ...patch };
    setAnswers(merged);
    setInputValue("");
    setTagDraft("");
    setEmailValue("");
    setPhoneValue("");
    setInputError(null);

    const next = nextStepId(stepId, merged);
    if (next === "submit") {
      setMessages((prev) => [...prev, { from: "user", text: displayText }]);
      setPhase("submitting");
      void doSubmit(merged);
      return;
    }
    setMessages((prev) => [
      ...prev,
      { from: "user", text: displayText },
      { from: "bot", text: STEPS[next].prompt },
    ]);
    setStepId(next);
  }

  async function doSubmit(finalAnswers: Answers) {
    try {
      const response = await submitProfile(buildPayload(finalAnswers));
      setResult(response);
      setPhase("result");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      setPhase("error");
    }
  }

  function handleTextSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "text") return;
    const trimmed = inputValue.trim();
    if (!step.optional && !trimmed) {
      setInputError("This is required.");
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
    if (step.min !== undefined && num < step.min) {
      setInputError(`Must be at least ${step.min}.`);
      return;
    }
    if (step.max !== undefined && num > step.max) {
      setInputError(`Must be at most ${step.max}.`);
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

  function handleTagsSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "tags") return;
    const trimmed = tagDraft.trim();
    if (!trimmed) {
      advance("(skipped)", step.commit([], answers));
      return;
    }
    const result = validateCountryList(trimmed);
    if (!result.ok) {
      const quoted = result.invalidTokens.map((t) => `"${t}"`).join(", ");
      const noun = result.invalidTokens.length > 1 ? "countries" : "a country";
      setInputError(
        `We couldn't recognize ${quoted} as ${noun}. Enter real country names ` +
          "(comma-separated), or tap Skip.",
      );
      return;
    }
    advance(result.names.join(", "), step.commit(result.names, answers));
  }

  function handleContactSubmit(event: Event) {
    event.preventDefault();
    if (step.kind !== "contact") return;
    const email = emailValue.trim();
    const phone = phoneValue.trim();
    // Lightweight sanity checks -- the backend (EmailStr + a phone
    // field_validator) is the real source of truth; this just avoids an
    // obviously-wrong round trip before advancing.
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setInputError("Please enter a valid email address.");
      return;
    }
    if (/[a-zA-Z]/.test(phone) || phone.replace(/\D/g, "").length < 7) {
      setInputError("Please enter a valid phone number (at least 7 digits, no letters).");
      return;
    }
    advance(`${email}, ${phone}`, step.commit(email, phone, answers));
  }

  return (
    <div class="sgw-widget">
      <div class="sgw-transcript">
        {messages.map((m, i) => (
          <div key={i} class={`sgw-bubble sgw-bubble-${m.from}`}>
            {m.text}
          </div>
        ))}
        {phase === "submitting" && <div class="sgw-bubble sgw-bubble-bot">One moment...</div>}
        {phase === "error" && (
          <div class="sgw-bubble sgw-bubble-bot sgw-bubble-error">
            Something went wrong: {error}
          </div>
        )}
        {phase === "result" && result && (
          <div class="sgw-bubble sgw-bubble-bot">
            {result.status === "incomplete" ? (
              <>
                <p>We need a bit more before we can match you:</p>
                <ul>
                  {result.problems.map((p, i) => (
                    <li key={i}>{p}</li>
                  ))}
                </ul>
              </>
            ) : (
              <>
                <p>
                  Thanks! We've classified your profile. Full university matching is coming in
                  a future update -- for now, here's your category summary:
                </p>
                <ul>
                  {result.assigned_categories.map((c) => (
                    <li key={c}>{CATEGORY_BLURBS[c](result)}</li>
                  ))}
                </ul>
              </>
            )}
          </div>
        )}
      </div>

      {phase === "chatting" && (
        <div class="sgw-input-area">
          {step.kind === "text" && (
            <form onSubmit={handleTextSubmit}>
              <input
                autofocus
                maxLength={step.maxLength}
                value={inputValue}
                onInput={(e) => setInputValue((e.target as HTMLInputElement).value)}
                placeholder="Type your answer..."
              />
              <button type="submit">Send</button>
              {step.optional && (
                <button type="button" onClick={handleSkip}>
                  Skip
                </button>
              )}
            </form>
          )}

          {step.kind === "number" && (
            <form onSubmit={handleNumberSubmit}>
              <input
                autofocus
                type="number"
                step={getNumberStepAttr(stepId, answers)}
                value={inputValue}
                onInput={(e) => setInputValue((e.target as HTMLInputElement).value)}
                placeholder="Type a number..."
              />
              <button type="submit">Send</button>
              {step.optional && (
                <button type="button" onClick={handleSkip}>
                  Skip
                </button>
              )}
            </form>
          )}

          {step.kind === "tags" && (
            <form onSubmit={handleTagsSubmit}>
              <input
                autofocus
                value={tagDraft}
                onInput={(e) => setTagDraft((e.target as HTMLInputElement).value)}
                placeholder="e.g. United Kingdom, Canada"
              />
              <button type="submit">Send</button>
              <button type="button" onClick={handleSkip}>
                Skip
              </button>
            </form>
          )}

          {step.kind === "yesno" && (
            <div class="sgw-choice-row">
              <button type="button" onClick={() => handleYesNo(true)}>
                Yes
              </button>
              <button type="button" onClick={() => handleYesNo(false)}>
                No
              </button>
            </div>
          )}

          {step.kind === "select" && (
            <div class="sgw-choice-row">
              {step.options.map((opt) => (
                <button key={opt.value} type="button" onClick={() => handleSelect(opt.value, opt.label)}>
                  {opt.label}
                </button>
              ))}
            </div>
          )}

          {step.kind === "contact" && (
            <form onSubmit={handleContactSubmit}>
              <input
                autofocus
                type="email"
                value={emailValue}
                onInput={(e) => setEmailValue((e.target as HTMLInputElement).value)}
                placeholder="Email address"
              />
              <input
                type="tel"
                value={phoneValue}
                onInput={(e) => setPhoneValue((e.target as HTMLInputElement).value)}
                placeholder="Phone number"
              />
              <button type="submit">Send</button>
            </form>
          )}

          {inputError && <p class="sgw-input-error">{inputError}</p>}
        </div>
      )}
    </div>
  );
}
