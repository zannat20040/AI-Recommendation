import { LoginForm } from "@/components/LoginForm";

// Server Component -- no "use client" here. The brand panel below is 100%
// static (zero data, zero interactivity: "1,284 universities live" etc. is
// illustrative copy, not wired to live counts -- this screen is pre-auth,
// before any session exists to fetch real protected data from), and this
// route has no RBAC gate (RouteGuard returns children unconditionally for
// /login), so there's no permission-check relocation risk in splitting it.
// Only the actual form -- the genuinely interactive piece -- stays client
// (components/LoginForm.tsx).
export default function LoginPage() {
  return (
    <div className="flex min-h-screen flex-wrap">
      {/* Hidden below sm -- a full split-screen brand panel has no room to
          breathe on a phone-sized viewport; the form alone is what a small
          device actually needs to sign in. */}
      <div className="relative hidden flex-1 basis-110 flex-col justify-between gap-10 overflow-hidden bg-primary bg-[radial-gradient(rgba(255,255,255,0.13)_1px,transparent_1px)] bg-size-[24px_24px] p-10 text-white sm:flex sm:p-14">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8.5 w-8.5 items-center justify-center rounded-[10px] bg-white font-display text-base font-bold text-primary">
            S
          </span>
          <span className="font-display text-sm font-bold">ShabujGlobal</span>
        </div>
        <div className="max-w-sm">
          <div className="mb-3.5 font-mono text-[10.5px] font-bold uppercase tracking-[0.16em] text-brand-tint">
            Admin console
          </div>
          <h2 className="font-display text-3xl font-bold leading-tight tracking-tight text-balance sm:text-4xl">
            The data behind every recommendation.
          </h2>
          <p className="mt-3.5 text-sm leading-relaxed text-white/70 text-balance">
            Sign in to manage universities, alumni records and the sources the matcher reads from.
          </p>
          {/* Illustrative copy matching the design reference verbatim -- not
              wired to live counts (this screen is pre-auth, before any
              session exists to fetch real protected data from). */}
          <div className="mt-6.5 flex flex-col gap-2.5">
            <div className="flex items-center gap-2.5 text-[13px] text-[#d5def0]">
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#4ade80]" />
              1,284 universities live
            </div>
            <div className="flex items-center gap-2.5 text-[13px] text-[#d5def0]">
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#fbbf24]" />
              Crawlers synced 12 min ago
            </div>
            <div className="flex items-center gap-2.5 text-[13px] text-[#d5def0]">
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#818cf8]" />
              Matcher v2.1.0
            </div>
          </div>
        </div>
        <p className="text-xs text-white/50">© 2026 ShabujGlobal · Internal use only</p>
      </div>

      <div className="flex flex-1 basis-100 items-center justify-center bg-paper p-10 sm:p-14">
        <div className="w-full max-w-sm">
          <div className="mb-6">
            <h1 className="font-display text-2xl font-bold tracking-tight text-ink">Sign in</h1>
            <p className="mt-1.5 text-sm text-ink-muted">Use your ShabujGlobal staff account.</p>
          </div>

          <LoginForm />
        </div>
      </div>
    </div>
  );
}
