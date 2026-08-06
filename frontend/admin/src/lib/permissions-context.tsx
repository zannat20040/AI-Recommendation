"use client";

import { createContext, useContext, useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { api } from "@/lib/api";

type PermissionsState = {
  // null while the initial fetch is in flight; RouteGuard treats that as
  // "loading", not "denied" -- see its own comment on why those must never
  // be conflated.
  permissionKeys: string[] | null;
  loading: boolean;
  // Real fields off the same /admin-auth/me response -- exposed here so the
  // sidebar and AccessDenied can show real "signed in as"/"your role" text
  // instead of inventing a display name we don't have.
  email: string | null;
  roleId: string | null;
};

const PermissionsContext = createContext<PermissionsState>({
  permissionKeys: null,
  loading: true,
  email: null,
  roleId: null,
});

// Fetches the current user's own role + permissions ONCE per app-shell
// mount (not once per page navigation -- Next.js client-side nav doesn't
// remount this provider, only the page content inside it), so route
// changes within the same session don't re-hit the backend. /login has no
// session yet, so it's skipped entirely -- fetching there would only ever
// 401 uselessly.
export function PermissionsProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [state, setState] = useState<PermissionsState>({
    permissionKeys: null,
    loading: true,
    email: null,
    roleId: null,
  });

  const isPublicRoute = pathname === "/login" || pathname === "/reset-password";

  useEffect(() => {
    if (isPublicRoute) {
      setState({ permissionKeys: null, loading: false, email: null, roleId: null });
      return;
    }
    let cancelled = false;
    api
      .me()
      .then((me) => {
        if (!cancelled) {
          setState({
            permissionKeys: me.permission_keys,
            loading: false,
            email: me.email,
            roleId: me.role_id,
          });
        }
      })
      .catch(() => {
        // A real 401 here (expired/forged session slipping past middleware's
        // cheap presence-only check) isn't this provider's job to handle --
        // the page's own data fetch will hit the same 401 and surface it
        // normally. Treat as "no permissions known yet", not a crash.
        if (!cancelled) setState({ permissionKeys: [], loading: false, email: null, roleId: null });
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- deliberately
    // NOT re-fetching on every pathname change, only when moving to/from a
    // public route (see the comment above) -- isPublicRoute collapses both
    // /login and /reset-password into one boolean so a transition BETWEEN
    // them (same outcome either way) doesn't re-run this needlessly, while
    // a transition to/from any protected page still does.
  }, [isPublicRoute]);

  return <PermissionsContext.Provider value={state}>{children}</PermissionsContext.Provider>;
}

export function usePermissions(): PermissionsState {
  return useContext(PermissionsContext);
}
