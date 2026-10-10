// Maps each real page route to the backend permission_key its data-fetching
// calls actually require (see the real require_permission dependencies in
// universities.py/alumni.py/student_submissions.py/admin_management.py --
// kept in sync by hand since these rarely change, same as ALL_PERMISSION_KEYS
// on the backend side not being auto-derived either).
//
// Longest/most-specific prefix wins (checked in array order below), so
// "/settings" must come before a hypothetical "/" catch-all, and dynamic
// segments like "/universities/[id]" are matched via the "/universities"
// prefix rather than listed individually.
const ROUTE_PERMISSIONS: { prefix: string; permission: string }[] = [
  // Must come before the general "/settings" entry below (longest-prefix-
  // first) -- this page triggers the same universities:write-gated backend
  // action as Scrape/Cutover/Purge (POST /embedding-migration/run), not a
  // user/role-management action, so it doesn't belong behind
  // admin:manage_users like every other /settings page.
  { prefix: "/settings/maintenance", permission: "universities:write" },
  { prefix: "/settings", permission: "admin:manage_users" },
  { prefix: "/activity", permission: "activity:read" },
  { prefix: "/alumni", permission: "alumni:read" },
  { prefix: "/records", permission: "records:read" },
  { prefix: "/leads", permission: "leads:read" },
  // Its own permission key, deliberately separate from universities:read --
  // a standalone route (not nested under /universities) specifically so a
  // future narrow data-entry role can be granted course_entries:* WITHOUT
  // also getting university management/scrape/PDF-upload/delete access.
  { prefix: "/course-entries", permission: "course_entries:read" },
  // Its own permission key (2026-10, real request), separate from
  // universities:read -- who can see per-run stage timing/progress is its
  // own Access Control toggle.
  { prefix: "/scrape-activity", permission: "scrape_activity:read" },
  { prefix: "/universities", permission: "universities:read" },
];

// The root "/" page IS the universities list -- handled separately since
// every other route above is also a non-root prefix of "/" and would
// otherwise need special-casing in the reverse direction.
const ROOT_PERMISSION = "universities:read";

// null return means "no permission required to render this route" (e.g.
// /login) -- distinct from "denied", which is a real, non-null mismatch.
export function getRequiredPermission(pathname: string): string | null {
  if (pathname === "/login") return null;
  if (pathname === "/") return ROOT_PERMISSION;
  const match = ROUTE_PERMISSIONS.find((r) => pathname.startsWith(r.prefix));
  return match?.permission ?? null;
}
