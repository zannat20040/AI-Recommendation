"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type UniversitySummary } from "@/lib/api";
import { usePermissions } from "@/lib/permissions-context";
import {
  IconDatabase,
  IconGraduationCap,
  IconLock,
  IconLogout,
  IconSettings,
  IconTrendUp,
  IconUsers,
} from "@/components/icons";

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
      { href: "/settings/user-management", label: "User management", icon: IconSettings },
      { href: "/settings/access-control", label: "Access control", icon: IconLock },
    ],
  },
];

const NARROW_BREAKPOINT_PX = 940;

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
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(null);

  useEffect(() => {
    function sync() {
      setNarrow(window.innerWidth < NARROW_BREAKPOINT_PX);
    }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  // Only fetched once permissionKeys confirms this role can actually read
  // universities -- a role without it would just 403, so skip the wasted
  // call and quietly show no sync-health widget rather than an error state
  // for a sidebar decoration.
  useEffect(() => {
    if (pathname === "/login" || !permissionKeys?.includes("universities:read")) return;
    let cancelled = false;
    api
      .listUniversities()
      .then((list) => {
        if (!cancelled) setUniversities(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [pathname, permissionKeys]);

  if (pathname === "/login") {
    return null;
  }

  async function logOut() {
    await fetch("/api/logout", { method: "POST" }).catch(() => undefined);
    router.push("/login");
  }

  const initials = email ? email.slice(0, 2).toUpperCase() : "··";

  return (
    <aside
      className={`sticky top-0 flex h-screen shrink-0 flex-col gap-[22px] overflow-hidden border-r border-line bg-surface pt-[18px] px-3.5 pb-3.5 ${narrow ? "w-17.5" : "w-62.5"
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
            <div className="mt-px truncate text-[11px] text-ink-faint">ShabujGlobal Admin console</div>
          </div>
        )}
      </div>

      <nav className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto">
        {NAV_SECTIONS.map((section) => (
          <div key={section.heading} className="flex flex-col gap-0.5">
            {!narrow && (
              <div className="px-2.5 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.11em] text-ink-subtle">
                {section.heading}
              </div>
            )}
            {section.items.map((item) => {
              const active =
                item.href === "/" ? pathname === "/" : (pathname?.startsWith(item.href) ?? false);
              const Icon = item.icon;
              // Icon stroke is a separate color from the link's own text --
              // the reference decouples them (every nav icon defaults to
              // --color-ink-faint regardless of its label's text color, the
              // active item's icon switches to primary same as its text,
              // Records uses the brand teal, and Leads uses a one-off
              // purple #7C3AED) even at rest. Only the reference's "24 new"
              // BADGE next to Leads is left off (no real count backs it in
              // this app) -- the icon's own color isn't a data claim, so it
              // still matches the reference exactly.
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
                  style={active ? { boxShadow: "inset 2px 0 0 var(--color-primary)" } : undefined}
                  className={`flex items-center gap-[11px] px-2.5 py-[9px] text-[13.5px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-primary ${active
                      ? "rounded-r-lg bg-[#eef2fb] font-semibold text-primary"
                      : "rounded-lg text-ink-nav hover:bg-hover-subtle hover:text-ink"
                    }`}
                >
                  <Icon className={`h-[17px] w-[17px] shrink-0 ${iconColorClass}`} />
                  {!narrow && (
                    <>
                      <span className="truncate">{item.label}</span>
                      {item.href === "/" && universities && (
                        <span className="ml-auto rounded-full border border-[#d6deef] bg-surface px-[7px] py-px font-mono text-[10.5px] font-bold text-primary">
                          {universities.length}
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
            <div className="truncate text-[12.5px] font-semibold text-ink">{email ?? "…"}</div>
            <div className="truncate text-[11px] text-ink-faint">{roleId ?? ""}</div>
          </div>
        )}
        <button
          type="button"
          onClick={logOut}
          title="Log out"
          className="flex h-[28px] w-[28px] shrink-0 items-center justify-center rounded-md border border-line text-ink-faint outline-none hover:bg-hover-subtle hover:text-ink focus-visible:ring-2 focus-visible:ring-primary"
        >
          <IconLogout className="h-3.5 w-3.5" />
        </button>
      </div>
    </aside>
  );
}

