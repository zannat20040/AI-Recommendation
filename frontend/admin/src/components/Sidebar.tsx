"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { usePermissions } from "@/lib/permissions-context";
import { getRequiredPermission } from "@/lib/route-permissions";
import {
  IconActivity,
  IconDatabase,
  IconFileText,
  IconGraduationCap,
  IconLock,
  IconLogout,
  IconRefresh,
  IconSettings,
  IconTrendUp,
  IconUsers,
} from "@/components/icons";

// How often the sidebar pings its own presence while this admin has any
// page open -- see the heartbeat effect below. Kept well under the
// backend's PRESENCE_TTL_SECONDS (90s) so one missed tick never flickers
// someone offline on the Team Activity page.
const HEARTBEAT_INTERVAL_MS = 30_000;

type NavItem = { href: string; label: string; icon: typeof IconGraduationCap };
type NavSection = { heading: string; items: NavItem[] };

// Only real, working destinations -- no placeholder links to pages that
// don't exist (the design reference has a few of those, e.g. "Overview"/
// "Sources" as their own nav items; this app doesn't have separate pages
// for those, so they're left out rather than faked). "Access control" WAS
// one of these placeholders too, until 2026-08-06: role/permission
// management got split off settings/users/page.tsx onto its own route
// (settings/access-control/page.tsx), so it's real now -- same
// "admin:manage_users" permission gate as User management
// (route-permissions.ts's "/settings" prefix already covers it, no change
// needed there). Same day, the old settings/users/page.tsx (Staff accounts
// create/list/role-assign) moved onto its own settings/user-management
// route too -- content/logic untouched, just relocated + relabeled off the
// generic "Settings" name.
const NAV_SECTIONS: NavSection[] = [
  {
    heading: "Workspace",
    items: [
      { href: "/", label: "Universities", icon: IconGraduationCap },
      { href: "/alumni", label: "Alumni", icon: IconUsers },
      { href: "/course-entries", label: "Course Entries", icon: IconFileText },
    ],
  },
  {
    heading: "Data",
    items: [
      { href: "/records", label: "Records", icon: IconDatabase },
      { href: "/leads", label: "Leads", icon: IconTrendUp },
    ],
  },
  {
    heading: "System",
    items: [
      { href: "/activity", label: "Team Activity", icon: IconActivity },
      {
        href: "/settings/user-management",
        label: "User management",
        icon: IconSettings,
      },
      {
        href: "/settings/access-control",
        label: "Access control",
        icon: IconLock,
      },
      {
        href: "/settings/maintenance",
        label: "Maintenance",
        icon: IconRefresh,
      },
    ],
  },
];

const NARROW_BREAKPOINT_PX = 940;

// One real API call per badge, each gated on the same permission its own
// page already requires -- a role without it would just 403, so this skips
// the wasted call and quietly shows no badge rather than an error state for
// a sidebar decoration. listRecords/listLeads/listAdminRoles are already
// the same unbounded, uncapped calls their own pages use for their own tab
// counters, so these badges can't disagree with what the page itself shows.
// alumniCount is the one exception: alumniStored() alone only returns a
// 20-row "recently stored" browsing window (see its own comment in
// api.ts), which would undercount past 20 -- /alumni/count is a real,
// dedicated backend total instead.
const COUNT_SOURCES: Record<
  string,
  { permission: string; fetch: () => Promise<number> }
> = {
  "/": {
    permission: "universities:read",
    fetch: () => api.listUniversities().then((l) => l.length),
  },
  "/alumni": {
    permission: "alumni:read",
    fetch: () => api.alumniCount().then((r) => r.total),
  },
  "/records": {
    permission: "records:read",
    fetch: () => api.listRecords().then((l) => l.length),
  },
  "/leads": {
    permission: "leads:read",
    fetch: () => api.listLeads().then((l) => l.length),
  },
  "/settings/access-control": {
    permission: "admin:manage_users",
    fetch: () => api.listAdminRoles().then((l) => l.length),
  },
  "/settings/user-management": {
    permission: "admin:manage_users",
    fetch: () => api.listAdminUsers().then((l) => l.length),
  },
  // Total PDF count across every university (sum of each university's
  // course_entry_count), not a count of universities -- a raw university
  // count doesn't reflect how much course data actually exists.
  "/course-entries": {
    permission: "course_entries:read",
    fetch: () =>
      api
        .listUniversitiesForCourseEntries()
        .then((l) => l.reduce((sum, u) => sum + u.course_entry_count, 0)),
  },
};

// Replaces the old horizontal SiteHeader with a persistent left sidebar,
// per the current design reference. Same real behavior as before (active-
// route highlighting, hidden on /login, real sign-out) plus a real user
// info block (email/role straight off usePermissions() -- no invented
// display name, since /admin-auth/me doesn't return one).
export function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();
  const { email, roleId, permissionKeys } = usePermissions();
  const [narrow, setNarrow] = useState(false);
  const [counts, setCounts] = useState<Record<string, number>>({});

  useEffect(() => {
    function sync() {
      setNarrow(window.innerWidth < NARROW_BREAKPOINT_PX);
    }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  // Reports this admin's own presence + current page -- needs no
  // permission (see activity.py's router docstring), so this runs
  // whenever anyone is logged in, independent of the permissionKeys gate
  // the badge-count effect below waits on. Only pings while the tab is
  // actually visible, so a forgotten background tab doesn't count as
  // "active" on the Team Activity page.
  useEffect(() => {
    if (
      pathname === "/login" ||
      pathname === "/reset-password" ||
      pathname === "/forgot-password"
    )
      return;
    function ping() {
      if (document.visibilityState !== "visible") return;
      api.sendHeartbeat(pathname ?? "/").catch(() => undefined);
    }
    ping();
    const interval = setInterval(ping, HEARTBEAT_INTERVAL_MS);
    document.addEventListener("visibilitychange", ping);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", ping);
    };
  }, [pathname]);

  useEffect(() => {
    if (
      pathname === "/login" ||
      pathname === "/reset-password" ||
      pathname === "/forgot-password" ||
      !permissionKeys
    )
      return;
    let cancelled = false;
    for (const [href, source] of Object.entries(COUNT_SOURCES)) {
      if (!permissionKeys.includes(source.permission)) continue;
      source
        .fetch()
        .then((n) => {
          if (!cancelled) setCounts((prev) => ({ ...prev, [href]: n }));
        })
        .catch(() => undefined);
    }
    return () => {
      cancelled = true;
    };
  }, [pathname, permissionKeys]);

  if (
    pathname === "/login" ||
    pathname === "/reset-password" ||
    pathname === "/forgot-password"
  ) {
    return null;
  }

  // permissionKeys === null means the one /admin-auth/me fetch is still in
  // flight (same convention the COUNT_SOURCES effect above already uses) --
  // show every item until it resolves rather than flash an empty/wrong
  // sidebar, matching RouteGuard's own "don't conflate loading with denied"
  // precedent. Once resolved, a role missing a section's every item drops
  // the whole heading rather than rendering it over nothing.
  const visibleSections = NAV_SECTIONS.map((section) => ({
    ...section,
    items: section.items.filter((item) => {
      if (permissionKeys === null) return true;
      const required = getRequiredPermission(item.href);
      return required === null || permissionKeys.includes(required);
    }),
  })).filter((section) => section.items.length > 0);

  async function logOut() {
    await fetch("/api/logout", { method: "POST" }).catch(() => undefined);
    router.push("/login");
  }

  const initials = email ? email.slice(0, 2).toUpperCase() : "··";

  return (
    <aside
      className={`sticky top-0 flex h-screen shrink-0 flex-col gap-[22px] overflow-hidden border-r border-line bg-surface pt-[18px] px-3.5 pb-3.5 ${
        narrow ? "w-17.5" : "w-62.5"
      }`}
    >
      <div className="flex items-center gap-[11px] px-1">
        <span className="flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-[10px] bg-primary font-display text-base font-bold tracking-[-0.02em] text-white">
          S
        </span>
        {!narrow && (
          <div className="min-w-0">
            <div className="truncate font-display text-[14.5px] font-bold tracking-[-0.02em] text-ink-strong">
              AI COUNCELLOR
            </div>
            <div className="mt-px truncate text-[11px] text-ink-faint">
              ShabujGlobal Admin console
            </div>
          </div>
        )}
      </div>

      <nav className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto">
        {visibleSections.map((section) => (
          <div key={section.heading} className="flex flex-col gap-0.5">
            {!narrow && (
              <div className="px-2.5 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.11em] text-ink-subtle">
                {section.heading}
              </div>
            )}
            {section.items.map((item) => {
              const active =
                item.href === "/"
                  ? pathname === "/"
                  : (pathname?.startsWith(item.href) ?? false);
              const Icon = item.icon;
              // Icon stroke is a separate color from the link's own text --
              // the reference decouples them (every nav icon defaults to
              // --color-ink-faint regardless of its label's text color, the
              // active item's icon switches to primary same as its text,
              // Records uses the brand teal, and Leads uses a one-off
              // purple #7C3AED) even at rest. The count badge (below) reuses
              // this exact class so it always matches its own item's icon,
              // active or not -- rather than the reference's hardcoded "24
              // new" next to Leads, which had no real count behind it.
              const iconColorClass = active
                ? "text-primary"
                : item.href === "/records"
                  ? "text-brand"
                  : item.href === "/leads"
                    ? "text-[#7c3aed]"
                    : "text-ink-faint";
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  title={item.label}
                  className={`flex items-center gap-[11px] px-2.5 py-[9px] text-[13.5px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                    active
                      ? "rounded-r-lg bg-[#eef2fb] font-semibold text-primary shadow-[inset_2px_0_0_var(--color-primary)]"
                      : "rounded-lg text-ink-nav hover:bg-hover-subtle hover:text-ink"
                  }`}
                >
                  <Icon
                    className={`h-[17px] w-[17px] shrink-0 ${iconColorClass}`}
                  />
                  {!narrow && (
                    <>
                      <span className="truncate">{item.label}</span>
                      {counts[item.href] !== undefined && (
                        <span
                          className={`ml-auto rounded-full border border-[#d6deef] bg-surface px-[7px] py-px font-mono text-[10.5px] font-bold ${iconColorClass}`}
                        >
                          {counts[item.href]}
                        </span>
                      )}
                    </>
                  )}
                </Link>
              );
            })}
          </div>
        ))}
      </nav>

      {/* Narrow (icon-rail) mode stacks avatar above the logout button --
          side by side they need ~68px (30px avatar + 10px gap + 28px
          button) but the rail's own content width is only ~42px
          (70px rail minus the aside's 14px+14px horizontal padding), so a
          row layout overflowed the rail into the page below it. */}
      <div
        className={`flex border-t border-line pt-3 ${
          narrow ? "flex-col items-center gap-2" : "items-center gap-2.5"
        }`}
      >
        <span className="flex h-[30px] w-[30px] shrink-0 items-center justify-center rounded-full bg-[#dde5f4] text-[11.5px] font-bold text-primary">
          {initials}
        </span>
        {!narrow && (
          <div className="min-w-0 flex-1">
            <div className="truncate text-[12.5px] font-semibold text-ink">
              {email ?? "…"}
            </div>
            <div className="truncate text-[11px] text-ink-faint">
              {roleId ?? ""}
            </div>
          </div>
        )}
        <button
          type="button"
          onClick={logOut}
          title="Log out"
          aria-label="Log out"
          className="flex h-[28px] w-[28px] shrink-0 items-center justify-center rounded-md border border-line text-ink-faint outline-none hover:bg-hover-subtle hover:text-ink focus-visible:ring-2 focus-visible:ring-primary"
        >
          <IconLogout className="h-3.5 w-3.5" />
        </button>
      </div>
    </aside>
  );
}
