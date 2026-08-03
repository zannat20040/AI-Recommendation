"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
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
    <div className="mx-auto flex min-h-[70vh] max-w-sm flex-col justify-center">
      <div className="mb-8 text-center">
        <span
          className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-primary text-xl font-extrabold text-white"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          S
        </span>
        <h1
          className="text-2xl font-extrabold tracking-tight text-white"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          ShabujGlobal Admin
        </h1>
        <p className="mt-1.5 text-sm text-ink-muted">Sign in to continue</p>
      </div>

      <form onSubmit={submit} className="flex flex-col gap-4 rounded-2xl bg-surface p-6.5" noValidate>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Email</span>
          <input
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Password
          </span>
          <input
            type="password"
            required
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>

        {error && (
          <p className="rounded-xl border border-status-red/30 bg-status-red/10 px-3.5 py-2.5 text-xs font-semibold text-status-red-tint">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="mt-2 h-12 rounded-xl bg-primary text-sm font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {submitting ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
