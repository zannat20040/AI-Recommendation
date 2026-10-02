"use client";

import { useState } from "react";
import Link from "next/link";
import { api, ApiError } from "@/lib/api";

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

// Public self-service entry point (2026-10) into the same reset-token+email
// flow /settings/user-management's own reset icon already triggers -- the
// difference is WHO can trigger it, not how the reset itself works. The
// backend never reveals whether an email matches a real account (same
// enumeration-prevention posture login already has), so this page shows the
// exact same generic "if that email is registered..." message on every
// submit -- it must never say "sent" vs "no such account" differently, or
// the UI itself would leak what the backend deliberately doesn't.
export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    const invalid = !EMAIL_PATTERN.test(email.trim());
    setEmailError(invalid ? "Enter a valid email address" : null);
    if (invalid) return;

    setSubmitting(true);
    try {
      await api.forgotPassword(email.trim());
      setDone(true);
    } catch (exc) {
      setError(
        exc instanceof ApiError ? exc.message : "We couldn't reach the server. Please try again.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-paper p-10">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex items-center gap-2.5">
          <span className="flex h-8.5 w-8.5 items-center justify-center rounded-[10px] bg-primary font-display text-base font-bold text-white">
            S
          </span>
          <span className="font-display text-sm font-bold text-ink-strong">ShabujGlobal</span>
        </div>

        {done ? (
          <div className="rounded-2xl border border-line bg-surface px-4.5 py-4">
            <h1 className="font-display text-lg font-bold text-ink">Check your email</h1>
            <p className="mt-1.5 text-sm text-ink-muted">
              If that email is registered, we&apos;ve sent a link to reset the password. It
              expires in 30 minutes.
            </p>
            <Link
              href="/login"
              className="mt-4 inline-flex h-11 items-center justify-center rounded-xl bg-primary px-5 text-sm font-bold text-white hover:bg-primary/90"
            >
              Back to sign in
            </Link>
          </div>
        ) : (
          <>
            <div className="mb-6">
              <h1 className="font-display text-2xl font-bold tracking-tight text-ink">
                Reset your password
              </h1>
              <p className="mt-1.5 text-sm text-ink-muted">
                Enter your work email and we&apos;ll send you a reset link.
              </p>
            </div>

            <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
              <label className="flex flex-col gap-2 text-sm">
                <span className="font-semibold text-ink">Work email</span>
                <input
                  type="email"
                  autoComplete="email"
                  placeholder="you@shabujglobal.com"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    setEmailError(null);
                  }}
                  className={`rounded-xl border bg-surface px-3.5 py-3 text-sm text-ink outline-none placeholder:text-ink-muted/50 focus-visible:ring-2 focus-visible:ring-primary ${
                    emailError ? "border-status-red" : "border-line"
                  }`}
                />
                {emailError && (
                  <span className="text-xs font-semibold text-status-red">{emailError}</span>
                )}
              </label>

              {error && (
                <p className="rounded-xl border border-status-red-line bg-status-red-bg px-3.5 py-2.5 text-xs font-semibold text-status-red-tint">
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={submitting}
                className="mt-2 h-12 rounded-xl bg-primary text-sm font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
              >
                {submitting ? "Sending…" : "Send reset link"}
              </button>

              <Link
                href="/login"
                className="text-center text-[12.5px] font-medium text-[#1d4ed8] hover:text-primary-hover hover:underline"
              >
                Back to sign in
              </Link>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
