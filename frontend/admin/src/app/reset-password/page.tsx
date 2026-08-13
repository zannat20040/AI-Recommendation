"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { api, ApiError } from "@/lib/api";
import { IconEye, IconEyeOff } from "@/components/icons";

// Matches login/page.tsx's own MIN_PASSWORD_LENGTH exactly -- both are
// front-end pre-checks for the SAME real backend gate
// (admin_users._check_password_strength), not independent rules.
const MIN_PASSWORD_LENGTH = 12;

// useSearchParams() requires a Suspense boundary in the App Router even
// for a fully client-rendered page -- this wrapper is that boundary, not
// a loading-state decision (the real page has nothing worth showing a
// spinner for in the gap, hence fallback={null}).
export default function ResetPasswordPage() {
  return (
    <Suspense fallback={null}>
      <ResetPasswordForm />
    </Suspense>
  );
}

function ResetPasswordForm() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token") ?? "";

  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    const passwordInvalid = password.length < MIN_PASSWORD_LENGTH;
    const confirmInvalid = password !== confirmPassword;
    setPasswordError(passwordInvalid ? `Use at least ${MIN_PASSWORD_LENGTH} characters` : null);
    setConfirmError(confirmInvalid ? "Passwords don't match" : null);
    if (passwordInvalid || confirmInvalid) return;

    setSubmitting(true);
    try {
      await api.resetPassword(token, password);
      setDone(true);
    } catch (exc) {
      setError(
        exc instanceof ApiError
          ? exc.message
          : "We couldn't reach the server. Please try again.",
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

        {!token ? (
          <div className="rounded-2xl border border-status-red-line bg-status-red-bg px-4.5 py-4">
            <h1 className="font-display text-lg font-bold text-ink">Invalid reset link</h1>
            <p className="mt-1.5 text-sm text-status-red-tint">
              This link is missing its reset token. Ask an administrator to send a new one from
              the User management page.
            </p>
          </div>
        ) : done ? (
          <div className="rounded-2xl border border-line bg-surface px-4.5 py-4">
            <h1 className="font-display text-lg font-bold text-ink">Password updated</h1>
            <p className="mt-1.5 text-sm text-ink-muted">
              Your password has been changed. Any previous session has been signed out.
            </p>
            <Link
              href="/login"
              className="mt-4 inline-flex h-11 items-center justify-center rounded-xl bg-primary px-5 text-sm font-bold text-white hover:bg-primary/90"
            >
              Continue to sign in
            </Link>
          </div>
        ) : (
          <>
            <div className="mb-6">
              <h1 className="font-display text-2xl font-bold tracking-tight text-ink">
                Choose a new password
              </h1>
              <p className="mt-1.5 text-sm text-ink-muted">
                This link can only be used once and expires 30 minutes after it was sent.
              </p>
            </div>

            <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
              <label className="flex flex-col gap-2 text-sm">
                <span className="font-semibold text-ink">New password</span>
                <div className="relative">
                  <input
                    type={showPassword ? "text" : "password"}
                    autoComplete="new-password"
                    placeholder="••••••••"
                    value={password}
                    onChange={(e) => {
                      setPassword(e.target.value);
                      setPasswordError(null);
                    }}
                    className={`w-full rounded-xl border bg-surface px-3.5 py-3 pr-11 text-sm text-ink outline-none placeholder:text-ink-muted/50 focus-visible:ring-2 focus-visible:ring-primary ${
                      passwordError ? "border-status-red" : "border-line"
                    }`}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    aria-pressed={showPassword}
                    className="absolute right-3 top-1/2 flex -translate-y-1/2 items-center justify-center text-ink-muted outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
                  >
                    {showPassword ? <IconEyeOff className="h-4 w-4" /> : <IconEye className="h-4 w-4" />}
                  </button>
                </div>
                {passwordError && (
                  <span className="text-xs font-semibold text-status-red">{passwordError}</span>
                )}
              </label>

              <label className="flex flex-col gap-2 text-sm">
                <span className="font-semibold text-ink">Confirm new password</span>
                <input
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  placeholder="••••••••"
                  value={confirmPassword}
                  onChange={(e) => {
                    setConfirmPassword(e.target.value);
                    setConfirmError(null);
                  }}
                  className={`w-full rounded-xl border bg-surface px-3.5 py-3 text-sm text-ink outline-none placeholder:text-ink-muted/50 focus-visible:ring-2 focus-visible:ring-primary ${
                    confirmError ? "border-status-red" : "border-line"
                  }`}
                />
                {confirmError && (
                  <span className="text-xs font-semibold text-status-red">{confirmError}</span>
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
                {submitting ? "Updating…" : "Update password"}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
