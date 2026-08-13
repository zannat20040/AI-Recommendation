"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { IconEye, IconEyeOff } from "@/components/icons";

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
// Every real admin password is created via settings/user-management's own 12-char
// minimum (see that page's <input minLength={12}>) -- so any correctly
// provisioned account's real password is always >= 12 chars. Flagging
// shorter input here is a real, grounded pre-check, not an invented rule.
const MIN_PASSWORD_LENGTH = 12;

export function LoginForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [rememberMe, setRememberMe] = useState(true);
  const [showPassword, setShowPassword] = useState(false);
  const [emailError, setEmailError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    const emailInvalid = !EMAIL_PATTERN.test(email.trim());
    const passwordInvalid = password.length < MIN_PASSWORD_LENGTH;
    setEmailError(emailInvalid ? "Enter your work email" : null);
    setPasswordError(passwordInvalid ? "Password is too short" : null);
    if (emailInvalid || passwordInvalid) return;

    setSubmitting(true);
    try {
      const response = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      if (!response.ok) {
        const body: unknown = await response.json().catch(() => null);
        const detail =
          body !== null && typeof body === "object" && "detail" in body
            ? (body as { detail: unknown }).detail
            : undefined;
        setError(typeof detail === "string" ? detail : "Invalid email or password.");
        return;
      }
      router.push("/");
      router.refresh();
    } catch {
      setError("We couldn't reach the server. Please try again.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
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
        {emailError && <span className="text-xs font-semibold text-status-red">{emailError}</span>}
      </label>
      <label className="flex flex-col gap-2 text-sm">
        <span className="font-semibold text-ink">Password</span>
        <div className="relative">
          <input
            type={showPassword ? "text" : "password"}
            autoComplete="current-password"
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

      <div className="flex items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-[12.5px] font-medium text-ink-muted">
          <input
            type="checkbox"
            checked={rememberMe}
            onChange={(e) => setRememberMe(e.target.checked)}
            className="h-3.75 w-3.75 accent-primary"
          />
          Keep me signed in
        </label>
        {/* Still not wired -- a real reset flow exists now (2026-08-06,
            app/reset-password/page.tsx), but only admin-triggered (the
            reset icon in /settings/user-management), not self-serve
            from here. Left as a real, inert control (no onClick)
            rather than a fake href, so it visibly does nothing instead
            of misleadingly navigating anywhere. */}
        <button
          type="button"
          className="text-[12.5px] font-medium text-[#1d4ed8] hover:text-primary-hover hover:underline"
        >
          Forgot password?
        </button>
      </div>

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
        {submitting ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
