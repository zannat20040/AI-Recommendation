"use client";

import { usePathname } from "next/navigation";
import { AccessDenied } from "@/components/AccessDenied";
import { getRequiredPermission } from "@/lib/route-permissions";
import { usePermissions } from "@/lib/permissions-context";
import {
  AccessControlSkeleton,
  AlumniPageSkeleton,
  LeadsPageSkeleton,
  RecordsPageSkeleton,
  UniversitiesListSkeleton,
  UniversityDetailSkeleton,
  UserManagementSkeleton,
} from "@/components/skeletons/Skeleton";

// Route-shaped skeleton for the SAME pathname, reusing the exact matching
// rules below (order matters -- /universities/[id] must be checked before a
// bare "/settings"/"/universities" prefix could ever apply). Falls back to
// the Universities list shape for anything unmatched (e.g. a route added
// later without updating this list) rather than a blank screen.
function skeletonFor(pathname: string) {
  if (pathname.match(/^\/universities\/[^/]+$/)) return <UniversityDetailSkeleton />;
  if (pathname === "/") return <UniversitiesListSkeleton />;
  if (pathname.startsWith("/alumni")) return <AlumniPageSkeleton />;
  if (pathname.startsWith("/records")) return <RecordsPageSkeleton />;
  if (pathname.startsWith("/leads")) return <LeadsPageSkeleton />;
  if (pathname.startsWith("/settings/access-control")) return <AccessControlSkeleton />;
  if (pathname.startsWith("/settings")) return <UserManagementSkeleton />;
  return <UniversitiesListSkeleton />;
}

// Blocks a page's real content from ever rendering (and therefore from
// ever firing its own data fetches) when the logged-in user's role lacks
// the permission that route requires -- replaces the old behavior of the
// page shell loading normally with every data call silently 403ing
// underneath it. middleware.ts stays exactly as it was (auth presence
// only); this is a second, later checkpoint that knows about roles, which
// middleware deliberately doesn't (see its own comment on why).
// Also owns the "does this route get the padded, max-width app shell"
// decision -- /login and a denied AccessDenied screen are both full-bleed,
// own-viewport layouts (see their own components), while real page content
// gets the standard padded container. This is the one place that already
// knows all three states (login/denied/granted), so it's the natural owner
// rather than a separate wrapper component duplicating the same pathname/
// permission checks.
export function RouteGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { permissionKeys, loading } = usePermissions();
  const required = getRequiredPermission(pathname ?? "");

  if (required === null) {
    // No permission requirement for this route (e.g. /login) -- render
    // unconditionally, full-bleed, no need to even wait on the permissions
    // fetch.
    return <>{children}</>;
  }
  if (loading) {
    // Real fix (loading/error UI pass): this used to be a deliberate blank
    // (`return null`) -- resolves in one cheap request, same as any other
    // page's own initial data fetch, and avoids a flash of "denied" before
    // permissionKeys is known. Still true, but "avoid a flash of denied"
    // doesn't require a BLANK screen -- a route-shaped skeleton avoids the
    // same flash while also giving the user something real to look at
    // during this window (which reproduces on every fresh page load/
    // refresh, unlike each page's own post-mount fetch, which only
    // reproduces on first load of THIS session -- see this component's
    // own pathname-matching rules below, reused by skeletonFor()).
    return skeletonFor(pathname ?? "/");
  }
  if (!permissionKeys?.includes(required)) {
    return <AccessDenied requiredPermission={required} />;
  }
  // The university detail page and the university list page each handle
  // their own container (matching the reference design's full-viewport-width
  // layout with their own max-w+padding), distinct from the standard page
  // container used by every other gated page.
  if (pathname?.match(/^\/universities\/[^/]+$/) || pathname === "/" || pathname?.startsWith("/alumni") || pathname?.startsWith("/intakes") || pathname?.match(/^\/universities\/[^/]+\/courses/) || pathname?.startsWith("/records") || pathname?.startsWith("/leads") || pathname?.startsWith("/settings") || pathname?.startsWith("/activity")) {
    return <>{children}</>;
  }
  return <div className="mx-auto max-w-7xl px-6 py-8 sm:px-8">{children}</div>;
}
