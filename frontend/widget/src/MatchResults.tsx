import { useState } from "preact/hooks";
import { changeContactEmail, OtpVerifyError, resendOtp, verifyOtp } from "./api";
import type { MatchResult, RankedCandidate } from "./api";

// Static, never LLM-generated (2026-07-31 response-structure spec) --
// always shown once a real result (match or no_match) has resolved, in
// both branches below.
function BookingBlock() {
  return (
    <p class="tw:mt-4 tw:text-[12.5px] tw:leading-normal tw:text-widget-ink/60">
      Want more guidance? Book a free session with our counsellors:{" "}
      <a
        href="https://shabujglobal.com/apply"
        target="_blank"
        rel="noopener noreferrer"
        class="tw:font-semibold tw:text-widget-brand tw:underline"
      >
        Book now
      </a>
    </p>
  );
}

// Part C (2026-07-31): honest, visible label distinguishing which of the
// 3 matching tiers a SPECIFIC candidate actually came from. Widened
// 2026-08-02 (real bug fix): alumni_id alone used to be enough (only 2
// tiers existed), but a single response can now genuinely mix all three --
// an approved-corpus candidate was showing the generic fallback label,
// with no way for a student/counsellor to know it was a real,
// counsellor-approved precedent, not a plain semantic-similarity guess.
// `source` (RankedCandidate) is the real source of truth now, not alumni_id.
function SourceLabel({ candidate }: { candidate: RankedCandidate }) {
  const text =
    candidate.source === "alumni"
      ? "Based on a similar real student's outcome"
      : candidate.source === "approved_corpus"
        ? "Based on a similar counsellor-approved recommendation"
        : "Based on matching your profile against university data";
  return (
    <p class="tw:mt-1 tw:text-[11px] tw:font-semibold tw:uppercase tw:tracking-wide tw:text-widget-ink/40">
      {text}
    </p>
  );
}

// Complementary to Stage 1's own regex-based gibberish check (widget.py's
// _looks_like_gibberish, roadmap.md §9.17): a gentle notice, not an error --
// the student's real result still renders below it. Rendered above
// opening_message in both branches below since data_quality_note is sourced
// from the SAME reasoning call that also produces opening_message/closing_advice.
function DataQualityNote({ note }: { note: string }) {
  return (
    <div class="tw:mb-3 tw:rounded-lg tw:border tw:border-widget-ink/20 tw:bg-widget-ink/5 tw:p-3">
      <p class="tw:text-widget-ink/80">{note}</p>
    </div>
  );
}

// Part A (2026-07-31): a real result now ALWAYS fills to its target count
// (3 alumni-path / 5 fallback-path) -- most/all candidates in a typical
// real response are meets_threshold=false (real investigation: every
// realistic profile tested scored zero universities above the real
// confidence bar). These two card styles must never look the same: a
// confident match stays visually prominent; a below-threshold option is
// deliberately lighter/secondary so it's never mistaken for a confirmed
// strong fit, without hiding it or making it look like a rejection.
function CandidateCard({ candidate }: { candidate: RankedCandidate }) {
  const confident = candidate.meets_threshold;
  return (
    <li
      class={
        confident
          ? "tw:rounded-lg tw:border tw:border-widget-ink/15 tw:p-3"
          : "tw:rounded-lg tw:border tw:border-dashed tw:border-widget-ink/10 tw:bg-widget-ink/2 tw:p-3 tw:opacity-80"
      }
    >
      {!confident && (
        <p class="tw:mb-1 tw:text-[10.5px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-ink/45">
          Other option to consider
        </p>
      )}
      <p class="tw:font-semibold tw:text-white">
        {candidate.rank}. {candidate.university_name}
      </p>
      <SourceLabel candidate={candidate} />
      <p class="tw:mt-1.5 tw:whitespace-pre-line tw:text-widget-ink/80">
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
  );
}

// Email-OTP unlock (Sprint 8/9.x): a real server-side gate (see
// otp.redact_for_lock on the backend) -- the content below this point was
// NEVER sent to the browser while locked, so this renders inert placeholder
// shapes (a greeked-text skeleton), not a CSS blur() over real data. A CSS
// blur would require the real text to already be in the DOM/network
// response, which is exactly what the server-side gate exists to prevent.
function GhostCandidateCard() {
  return (
    <li class="tw:rounded-lg tw:border tw:border-dashed tw:border-widget-ink/10 tw:bg-widget-ink/2 tw:p-3" aria-hidden="true">
      <div class="tw:h-3.5 tw:w-2/3 tw:rounded tw:bg-widget-ink/15 tw:blur-[3px]" />
      <div class="tw:mt-2 tw:h-2.5 tw:w-1/3 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:mt-2 tw:h-2.5 tw:w-full tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:mt-1.5 tw:h-2.5 tw:w-4/5 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
    </li>
  );
}

function GhostAdviceBlock() {
  return (
    <div class="tw:mt-3 tw:space-y-1.5" aria-hidden="true">
      <div class="tw:h-2.5 tw:w-full tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:h-2.5 tw:w-5/6 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
      <div class="tw:h-2.5 tw:w-2/3 tw:rounded tw:bg-widget-ink/10 tw:blur-[3px]" />
    </div>
  );
}

type OtpStage = "idle" | "verifying" | "resending" | "changing_email";

// The verify form itself -- code input, resend, and a "wrong email?" escape
// hatch that switches to an inline email-change form. Owns its own local
// state; success is reported upward via onUnlocked with the FULL MatchResult
// (real server-side unlock, no client-side "reveal" of already-sent data --
// see verifyOtp's own docstring in api.ts).
function UnlockPanel({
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
    <div class="tw:mt-4 tw:rounded-xl tw:border tw:border-widget-primary/30 tw:bg-widget-primary/6 tw:p-4">
      <p class="tw:font-outfit tw:text-[13.5px] tw:font-bold tw:text-white">
        Verify your email to see your full results
      </p>
      <p class="tw:mt-1 tw:text-[12px] tw:text-widget-ink/70">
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
            class="tw:min-w-0 tw:flex-1 tw:rounded-lg tw:border tw:border-white/10 tw:bg-widget-paper tw:px-3.5 tw:py-2.5 tw:text-center tw:font-mono tw:text-[15px] tw:tracking-[0.3em] tw:text-white tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <button
            type="submit"
            disabled={stage === "verifying" || code.trim().length === 0}
            class="tw:shrink-0 tw:rounded-lg tw:bg-widget-primary tw:px-4 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:outline-none tw:disabled:opacity-50 tw:hover:bg-widget-primary-hover"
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
            type="email"
            value={newEmail}
            onInput={(e) => setNewEmail((e.target as HTMLInputElement).value)}
            placeholder="New email address"
            class="tw:min-w-0 tw:flex-1 tw:rounded-lg tw:border tw:border-white/10 tw:bg-widget-paper tw:px-3.5 tw:py-2.5 tw:text-[13px] tw:text-white tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <button
            type="submit"
            disabled={stage === "changing_email"}
            class="tw:shrink-0 tw:rounded-lg tw:bg-widget-primary tw:px-4 tw:py-2.5 tw:text-[12.5px] tw:font-bold tw:text-white tw:outline-none tw:disabled:opacity-50 tw:hover:bg-widget-primary-hover"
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
          class="tw:text-widget-brand-tint tw:underline tw:outline-none tw:disabled:opacity-50"
        >
          {stage === "resending" ? "Sending..." : "Resend code"}
        </button>
        <button
          type="button"
          onClick={() => setShowChangeEmail((v) => !v)}
          class="tw:text-widget-ink/50 tw:underline tw:outline-none"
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
  submissionId,
  onUnlocked,
}: {
  loading: boolean;
  result: MatchResult | null;
  error: string | null;
  onRetry: () => void;
  // Email-OTP unlock (Sprint 8/9.x): both null whenever there's no real
  // submission to unlock against (result.locked is always false in that
  // case too, per the backend's own "no submission_id -> never locked"
  // rule) -- the unlock panel only ever renders when both are present AND
  // result.locked is true.
  submissionId?: string | null;
  onUnlocked?: (result: MatchResult) => void;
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

  const unlockPanel =
    result.locked && submissionId && onUnlocked ? (
      <UnlockPanel submissionId={submissionId} onUnlocked={onUnlocked} />
    ) : null;

  if (result.path === "no_match" || result.ranked_candidates.length === 0) {
    return (
      <div class="tw:mt-4">
        {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
        {result.opening_message && (
          <p class="tw:font-semibold tw:text-white">{result.opening_message}</p>
        )}
        <p class="tw:mt-1 tw:text-widget-ink/80">
          {result.message ??
            "No strong match was found among current alumni or university records for this profile."}
        </p>
        {/* Guidance, not a match -- visually distinct (accent border/label)
            from a ranked-match card so it's never mistaken for one. Real
            content only when NOT locked; a locked no_match still shows the
            ghost placeholder + unlock panel instead. */}
        {!result.locked && result.improvement_advice && (
          <div class="tw:mt-3 tw:rounded-lg tw:border tw:border-widget-brand/30 tw:bg-widget-brand/5 tw:p-3">
            <p class="tw:text-[11px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-brand">
              Advisor note
            </p>
            <p class="tw:mt-1 tw:text-widget-ink/80">{result.improvement_advice}</p>
          </div>
        )}
        {result.locked && (
          <div class="tw:mt-3 tw:rounded-lg tw:border tw:border-widget-brand/30 tw:bg-widget-brand/5 tw:p-3">
            <p class="tw:text-[11px] tw:font-bold tw:uppercase tw:tracking-wide tw:text-widget-brand">
              Advisor note
            </p>
            <GhostAdviceBlock />
          </div>
        )}
        {!result.locked && result.closing_advice && (
          <p class="tw:mt-3 tw:text-widget-ink/80">{result.closing_advice}</p>
        )}
        {unlockPanel}
        <BookingBlock />
      </div>
    );
  }

  return (
    <div class="tw:mt-4">
      {result.data_quality_note && <DataQualityNote note={result.data_quality_note} />}
      <p class="tw:font-semibold tw:text-white">
        {result.opening_message || "Your best-fit universities:"}
      </p>
      <ul class="tw:mt-2 tw:space-y-3">
        {result.ranked_candidates.map((candidate) => (
          // rank is included so this can never collide even if the same
          // university somehow appears twice (backend dedupes this now,
          // but a duplicate React key silently breaks rendering rather
          // than erroring loudly -- not worth relying on the backend
          // invariant alone here)
          <CandidateCard
            key={`${candidate.master_university_id}-${candidate.rank}`}
            candidate={candidate}
          />
        ))}
        {result.locked &&
          Array.from({ length: result.locked_candidate_count ?? 0 }).map((_, i) => (
            <GhostCandidateCard key={`ghost-${i}`} />
          ))}
      </ul>
      {result.locked && result.locked_candidate_count ? (
        <p class="tw:mt-2 tw:text-[11.5px] tw:font-semibold tw:text-widget-ink/50">
          +{result.locked_candidate_count} more match
          {result.locked_candidate_count === 1 ? "" : "es"} -- verify your email to see{" "}
          {result.locked_candidate_count === 1 ? "it" : "them"}.
        </p>
      ) : null}
      {!result.locked && result.closing_advice && (
        <p class="tw:mt-3 tw:text-widget-ink/80">{result.closing_advice}</p>
      )}
      {unlockPanel}
      <BookingBlock />
    </div>
  );
}
