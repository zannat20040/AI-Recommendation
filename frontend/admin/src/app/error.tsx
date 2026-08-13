"use client";

import { useEffect } from "react";
import Link from "next/link";
import { IconAlert } from "@/components/icons";

// Root error boundary -- catches a render/throw error anywhere in any page
// under this layout (Sidebar/TopBar stay mounted and visible, since they're
// rendered by layout.tsx itself, outside the boundary error.tsx wraps).
// reset() is Next's own recovery function: re-mounts the segment that threw,
// giving the "Try again" button real retry behavior, not just a page reload.
export default function Error({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Unhandled page error:", error);
  }, [error]);

  return (
    <div className="flex min-h-[60vh] w-full flex-col items-center justify-center gap-5 px-6 py-16 text-center">
      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-status-red/10 text-status-red">
        <IconAlert className="h-6 w-6" />
      </span>
      <div className="max-w-sm">
        <h1 className="font-display text-xl font-bold tracking-[-0.02em] text-ink-strong">
          Something went wrong
        </h1>
        <p className="mt-2 text-[13.5px] leading-relaxed text-ink-muted text-pretty">
          We hit an unexpected error loading this page. It's been logged — try again, or head back
          to the dashboard.
        </p>
      </div>
      <div className="flex flex-wrap items-center justify-center gap-2.5">
        <button
          type="button"
          onClick={reset}
          className="inline-flex h-9.5 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-transparent bg-primary px-4 font-sans text-[15px] font-medium text-white outline-none transition hover:-translate-y-px hover:bg-primary-hover hover:shadow-[0_4px_14px_rgba(23,53,110,0.30)] focus-visible:shadow-(--shadow-focus-ring)"
        >
          Try again
        </button>
        <Link
          href="/"
          className="inline-flex h-9.5 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-line bg-transparent px-4 font-sans text-[15px] font-medium text-ink-black outline-none transition hover:-translate-y-px hover:border-ink-placeholder hover:bg-hover-subtle focus-visible:shadow-(--shadow-focus-ring)"
        >
          Back to dashboard
        </Link>
      </div>
    </div>
  );
}
