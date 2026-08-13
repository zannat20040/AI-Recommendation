import { useState } from "preact/hooks";
import { changeContactEmail, OtpVerifyError, resendOtp, verifyOtp } from "./api";
import type { MatchResult } from "./api";

type OtpStage = "idle" | "verifying" | "resending" | "changing_email";

// The verify form itself -- code input, resend, and a "wrong email?" escape
// hatch that switches to an inline email-change form. Owns its own local
// state; success is reported upward via onUnlocked with the FULL MatchResult
// (real server-side unlock, no client-side "reveal" of already-sent data --
// see verifyOtp's own docstring in api.ts).
export function UnlockPanel({
  submissionId,
  onUnlocked,
}: {
  submissionId: string;
  onUnlocked: (result: MatchResult) => void;
}) {
  const [code, setCode] = useState("");
  const [stage, setStage] = useState<OtpStage>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);
  const [showChangeEmail, setShowChangeEmail] = useState(false);
  const [newEmail, setNewEmail] = useState("");

  async function handleVerify(event: Event) {
    event.preventDefault();
    setStage("verifying");
    setMessage(null);
    setIsError(false);
    try {
      const unlocked = await verifyOtp(submissionId, code.trim());
      onUnlocked(unlocked);
    } catch (exc) {
      setIsError(true);
      if (exc instanceof OtpVerifyError) {
        if (exc.code === "expired") {
          setMessage("That code has expired or is no longer valid. Request a new one below.");
        } else if (exc.attemptsRemaining != null) {
          setMessage(`Incorrect code -- ${exc.attemptsRemaining} attempt(s) left.`);
        } else {
          setMessage("Incorrect code. Please try again.");
        }
      } else {
        setMessage("Something went wrong verifying that code. Please try again.");
      }
    } finally {
      setStage("idle");
    }
  }

  async function handleResend() {
    setStage("resending");
    setMessage(null);
    setIsError(false);
    try {
      const result = await resendOtp(submissionId);
      setIsError(!result.sent);
      setMessage(result.detail);
    } catch {
      setIsError(true);
      setMessage("Couldn't resend the code right now. Please try again shortly.");
    } finally {
      setStage("idle");
    }
  }

  async function handleChangeEmail(event: Event) {
    event.preventDefault();
    const trimmed = newEmail.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) {
      setIsError(true);
      setMessage("Please enter a valid email address.");
      return;
    }
    setStage("changing_email");
    setMessage(null);
    setIsError(false);
    try {
      const result = await changeContactEmail(submissionId, trimmed);
      setIsError(!result.sent);
      setMessage(result.detail);
      setShowChangeEmail(false);
      setCode("");
    } catch {
      setIsError(true);
      setMessage("Couldn't update your email right now. Please try again shortly.");
    } finally {
      setStage("idle");
    }
  }

  return (
    <div class="tw:mt-4 tw:rounded-xl tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:p-4">
      <p class="tw:text-[13.5px] tw:font-bold tw:text-[#0C1730]">
        Verify your email to see your full results
      </p>
      <p class="tw:mt-1 tw:text-[12px] tw:text-widget-ink-muted">
        We've sent a 6-digit code to your email. Enter it below to unlock the rest of your
        recommendation.
      </p>

      {!showChangeEmail ? (
        <form
          key="verify-code-form"
          onSubmit={handleVerify}
          class="tw:mt-3 tw:flex tw:flex-wrap tw:gap-2"
        >
          <input
            key="verify-code-input"
            value={code}
            onInput={(e) => setCode((e.target as HTMLInputElement).value)}
            inputMode="numeric"
            maxLength={6}
            placeholder="000000"
            aria-label="Verification code"
            class="tw:min-w-0 tw:flex-1 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-3.5 tw:py-2.5 tw:text-center tw:font-mono tw:text-[15px] tw:tracking-[0.3em] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <button
            type="submit"
            disabled={stage === "verifying" || code.trim().length === 0}
            class="tw:shrink-0 tw:rounded-lg tw:bg-widget-navy-deep tw:px-4 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:outline-none tw:disabled:opacity-50 tw:hover:bg-widget-primary "
          >
            {stage === "verifying" ? "Checking..." : "Verify"}
          </button>
        </form>
      ) : (
        // Real bug (2026-08-02): this form used to render as an unkeyed
        // <input> at the exact same tree position as the code form's own
        // <input> above -- Preact matches same-position/same-tag elements
        // across a ternary switch by REUSING the DOM node rather than
        // unmounting/remounting it, so maxLength={6}/inputMode="numeric"
        // from the code input leaked onto this one as a broken
        // maxlength="0" (confirmed via the real DOM, not just this JSX --
        // neither prop is declared here). A maxlength="0" input rejects
        // every keystroke at the native browser level before any JS event
        // even fires, which is why typing silently did nothing and
        // onInput never logged anything. Explicit `key`s on both forms/
        // inputs force a real unmount/remount on switch instead of prop-
        // patching a reused node -- the correct general fix (not just for
        // maxLength specifically), since any other future prop drift
        // between these two structurally-similar-but-different inputs
        // would otherwise leak the exact same way.
        <form
          key="change-email-form"
          onSubmit={handleChangeEmail}
          class="tw:mt-3 tw:flex tw:flex-wrap tw:gap-2"
        >
          <input
            key="change-email-input"
            value={newEmail}
            onInput={(e) => setNewEmail((e.target as HTMLInputElement).value)}
            type="email"
            placeholder="Enter a new email…"
            aria-label="New email address"
            class="tw:min-w-0 tw:flex-1 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-3.5 tw:py-2.5 tw:text-[13px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <button
            type="submit"
            disabled={stage === "changing_email"}
            class="tw:shrink-0 tw:rounded-lg tw:bg-widget-navy-deep tw:px-4 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:outline-none tw:disabled:opacity-50 tw:hover:bg-widget-primary"
          >
            {stage === "changing_email" ? "Updating..." : "Update & resend"}
          </button>
        </form>
      )}

      {message && (
        <p
          class={`tw:mt-2 tw:text-[11.5px] tw:font-semibold ${
            isError ? "tw:text-widget-error-tint" : "tw:text-widget-brand-tint"
          }`}
        >
          {message}
        </p>
      )}

      <div class="tw:mt-2.5 tw:flex tw:gap-3 tw:text-[11.5px] tw:font-semibold">
        <button
          type="button"
          onClick={handleResend}
          disabled={stage === "resending"}
          class="tw:text-widget-primary tw:underline tw:outline-none tw:disabled:opacity-50"
        >
          {stage === "resending" ? "Sending..." : "Resend code"}
        </button>
        <button
          type="button"
          onClick={() => setShowChangeEmail((v) => !v)}
          class="tw:text-widget-ink-muted tw:underline tw:outline-none"
        >
          {/* Real UX fix (2026-08-02): a real user landed on the
              email-change sub-form (via this same toggle) and read the
              missing code input as a bug, not a temporary swap -- "Cancel"
              alone didn't signal that anything was swapped OUT, just that
              this action could be undone. "← Back to code" names the other
              state directly, so the two sub-views read as a toggle at a
              glance rather than one looking broken. */}
          {showChangeEmail ? "← Back to code" : "Wrong email?"}
        </button>
      </div>
    </div>
  );
}
