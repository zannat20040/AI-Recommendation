"use client";

import { usePathname } from "next/navigation";
import { AccessDenied } from "@/components/AccessDenied";
import { getRequiredPermission } from "@/lib/route-permissions";
import { usePermissions } from "@/lib/permissions-context";

// Blocks a page's real content from ever rendering (and therefore from
// ever firing its own data fetches) when the logged-in user's role lacks
// the permission that route requires -- replaces the old behavior of the
// page shell loading normally with every data call silently 403ing
// underneath it. middleware.ts stays exactly as it was (auth presence
// only); this is a second, later checkpoint that knows about roles, which
// middleware deliberately doesn't (see its own comment on why).
export function RouteGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { permissionKeys, loading } = usePermissions();
  const required = getRequiredPermission(pathname ?? "");

  if (required === null) {
    // No permission requirement for this route (e.g. /login) -- render
    // unconditionally, no need to even wait on the permissions fetch.
    return <>{children}</>;
  }
  if (loading) {
    // Deliberately blank rather than a spinner -- this resolves in one
    // cheap request, same as any other page's own initial data fetch, and
    // avoids a flash of "denied" before permissionKeys is known.
    return null;
  }
  if (!permissionKeys?.includes(required)) {
    return <AccessDenied />;
  }
  return <>{children}</>;
}
