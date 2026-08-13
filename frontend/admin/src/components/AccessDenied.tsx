"use client";

import Link from "next/link";
import { usePermissions } from "@/lib/permissions-context";
import { IconLock } from "@/components/icons";

// Shown by RouteGuard instead of a page's real content when the logged-in
// user's role lacks the permission that route's data calls require. Purely
// a UX signal -- the backend's own require_permission already blocks the
// underlying data regardless of whether this ever renders (e.g. a direct
// API call bypasses this entirely and still gets a real 403).
export function AccessDenied({ requiredPermission }: { requiredPermission: string }) {
  const { email, roleId } = usePermissions();

  return (
    <div className="flex min-h-screen items-center justify-center bg-paper p-6">
      <div className="w-full max-w-lg overflow-hidden rounded-2xl border border-line bg-surface">
        <div className="flex items-center gap-3.5 bg-primary px-7 py-6">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[11px] bg-white/15 text-white">
            <IconLock className="h-4.5 w-4.5" />
          </span>
          <div>
            <div className="font-mono text-[10.5px] font-bold uppercase tracking-[0.16em] text-status-red-tint">
              403 · restricted
            </div>
            <div className="mt-1 font-display text-sm font-bold text-white">Access control</div>
          </div>
        </div>

        <div className="p-7">
          <h1 className="font-display text-xl font-bold tracking-tight text-ink text-balance">
            You don&apos;t have access to this page
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-ink-muted text-balance">
            Your account doesn&apos;t have the permission this section requires. Ask an admin to
            grant it, or head back to a section you can already use.
          </p>

          <div className="mt-4.5 flex flex-col overflow-hidden rounded-xl border border-line">
            <div className="flex items-center justify-between gap-3 border-b border-line px-3.5 py-2.5">
              <span className="text-xs text-ink-muted">Signed in as</span>
              <span className="text-xs font-semibold text-ink">{email ?? "—"}</span>
            </div>
            <div className="flex items-center justify-between gap-3 border-b border-line px-3.5 py-2.5">
              <span className="text-xs text-ink-muted">Your role</span>
              <span className="text-xs font-semibold text-primary">{roleId ?? "—"}</span>
            </div>
            <div className="flex items-center justify-between gap-3 px-3.5 py-2.5">
              <span className="text-xs text-ink-muted">Required permission</span>
              <span className="font-mono text-xs font-semibold text-status-amber">
                {requiredPermission}
              </span>
            </div>
          </div>

          <Link
            href="/"
            className="mt-5 flex h-11 items-center justify-center rounded-xl bg-primary text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
          >
            Back to Universities
          </Link>
        </div>
      </div>
    </div>
  );
}
