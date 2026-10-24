import { useState } from "preact/hooks";
import { requestReport } from "./api";

type Stage = "idle" | "sending";

// Replaces UnlockPanel (removed 2026-10, email-OTP unlock) -- rendered
// below the shallow-depth results always shown now, offering the full-
// depth report by email instead of an in-page unlock. Owns its own local
// state; no onUnlocked-style callback since nothing unlocks in-page
// anymore -- success just shows the server's own confirmation message.
//
// initialEmail pre-fills the field with whatever email the student already
// gave during the contact step (chat flow or upload flow) -- they
// shouldn't have to retype it. Still a plain editable input: typing a
// different address and submitting sends the report there instead, and
// the backend's own request-report route already overwrites the
// submission's email on file with whatever was actually submitted here
// (see app/api/routes/widget.py's request_report), so a changed address
// replaces the old one, not just a one-off send destination.
export function ReportRequestPanel({
  submissionId,
  initialEmail,
}: {
  submissionId: string;
  initialEmail?: string;
}) {
  const [email, setEmail] = useState(initialEmail ?? "");
  const [stage, setStage] = useState<Stage>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);
  const [sent, setSent] = useState(false);

  async function handleSubmit(event: Event) {
    event.preventDefault();
    const trimmed = email.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) {
      setIsError(true);
      setMessage("Please enter a valid email address.");
      return;
    }
    setStage("sending");
    setMessage(null);
    setIsError(false);
    try {
      const result = await requestReport(submissionId, trimmed);
      setIsError(!result.queued);
      setMessage(result.detail);
      setSent(result.queued);
    } catch {
      setIsError(true);
      setMessage("Couldn't send your report right now. Please try again shortly.");
    } finally {
      setStage("idle");
    }
  }

  return (
    <div class="tw:mt-4 tw:min-w-0 tw:rounded-xl tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:p-4">
      <p class="tw:text-[13.5px] tw:font-bold tw:text-[#0C1730]">
        Want the full details?
      </p>
      <p class="tw:mt-1 tw:text-[12px] tw:text-widget-ink-muted">
        Enter your email and we'll send your full, detailed report as a PDF.
      </p>

      {!sent && (
        <form onSubmit={handleSubmit} class="tw:mt-3 tw:flex tw:flex-wrap tw:gap-2">
          <input
            value={email}
            onInput={(e) => setEmail((e.target as HTMLInputElement).value)}
            type="email"
            placeholder="you@example.com"
            aria-label="Email address"
            class="tw:min-w-0 tw:flex-1 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-3.5 tw:py-2.5 tw:text-[13px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <button
            type="submit"
            disabled={stage === "sending"}
            class="tw:min-w-0 tw:shrink tw:whitespace-normal tw:rounded-lg tw:bg-widget-navy-deep tw:px-4 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:outline-none tw:disabled:opacity-50 tw:hover:bg-widget-primary"
          >
            {stage === "sending" ? "Sending..." : "Email me the full report"}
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
    </div>
  );
}
