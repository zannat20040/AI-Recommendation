// Shown by RouteGuard instead of a page's real content when the logged-in
// user's role lacks the permission that route's data calls require. Purely
// a UX signal -- the backend's own require_permission already blocks the
// underlying data regardless of whether this ever renders (e.g. a direct
// API call bypasses this entirely and still gets a real 403).
export function AccessDenied() {
  return (
    <div className="mx-auto flex min-h-[50vh] max-w-md flex-col items-center justify-center gap-3 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-status-red/10 text-2xl">
        🔒
      </div>
      <h1
        className="text-lg font-bold text-white"
        style={{ fontFamily: "var(--font-outfit), sans-serif" }}
      >
        No access to this page
      </h1>
      <p className="text-sm text-ink-muted">
        Your role doesn&apos;t have permission to view this section. Contact an admin if you
        think this is wrong.
      </p>
    </div>
  );
}
