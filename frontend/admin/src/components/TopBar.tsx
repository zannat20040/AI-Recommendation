"use client";

import { createContext, useContext, useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { IconBell } from "@/components/icons";

type BreadcrumbCtx = {
  crumb: string;
  setCrumb: (v: string) => void;
};

const BreadcrumbContext = createContext<BreadcrumbCtx>({
  crumb: "",
  setCrumb: () => {},
});

export function useBreadcrumb() {
  return useContext(BreadcrumbContext);
}

function guessCrumb(pathname: string): string {
  if (pathname === "/") return "Universities";
  if (pathname.startsWith("/alumni")) return "Alumni";
  if (pathname.startsWith("/records")) return "Records";
  if (pathname.startsWith("/leads")) return "Leads";
  if (pathname === "/course-entries") return "Course Entries";
  if (pathname.startsWith("/course-entries/")) return "";
  if (pathname === "/pipeline-agent") return "Pipeline Agent";
  if (pathname.startsWith("/pipeline-agent/")) return "";
  // More specific prefix first -- same ordering rule route-permissions.ts
  // already documents for its own prefix list, needed now that /settings
  // has two real sub-routes instead of one.
  if (pathname.startsWith("/settings/access-control")) return "Access control";
  if (pathname.startsWith("/settings/user-management"))
    return "User management";
  if (pathname.startsWith("/settings")) return "Settings";
  if (pathname.startsWith("/universities/")) return "";
  return "";
}

export function BreadcrumbProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const [crumb, setCrumb] = useState("");
  const baseCrumb = guessCrumb(pathname ?? "");

  useEffect(() => {
    setCrumb("");
  }, [pathname]);

  const display = crumb || baseCrumb;

  return (
    <BreadcrumbContext.Provider value={{ crumb: display, setCrumb }}>
      {children}
    </BreadcrumbContext.Provider>
  );
}

export function TopBar() {
  const { crumb } = useBreadcrumb();
  const pathname = usePathname();

  if (
    pathname === "/login" ||
    pathname === "/reset-password" ||
    pathname === "/forgot-password"
  )
    return null;

  const isAlumni =
    pathname?.startsWith("/alumni") ||
    pathname?.startsWith("/records") ||
    pathname?.startsWith("/leads") ||
    pathname?.startsWith("/settings");

  return (
    <header className="sticky top-0 z-6 bg-[rgba(255,255,255,0.86)] backdrop-blur-[10px] border-b border-line px-[clamp(16px,3vw,32px)] py-0 h-15.5 flex items-center gap-4">
      <div className="flex items-center gap-2.25 min-w-0">
        {isAlumni && (
          <a
            href="/"
            title="Back to universities"
            className="grid place-items-center w-7.5 h-7.5 flex-none rounded-[7px] border border-line bg-surface text-ink-nav no-underline hover:bg-hover-subtle hover:text-ink"
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="m15 18-6-6 6-6"></path>
            </svg>
          </a>
        )}
        <span className="text-[12.5px] text-ink-subtle whitespace-nowrap">
          Workspace
        </span>
        <span className="text-[#C7CDD9]">/</span>
        <span className="text-[13px] font-semibold text-ink whitespace-nowrap overflow-hidden text-ellipsis">
          {crumb}
        </span>
      </div>
      <div className="flex-1" />
      <div className="flex items-center gap-2.5">
        <button
          type="button"
          className="relative bg-surface border border-line rounded-lg w-8.5 h-8.5 grid place-items-center cursor-pointer text-ink-nav hover:bg-hover-subtle"
          aria-label="Notifications"
        >
          <IconBell className="h-[15px] w-[15px]" />
          <span className="absolute -top-0.75 -right-0.75 w-2 h-2 rounded-full bg-status-red border-2 border-surface" />
        </button>
      </div>
    </header>
  );
}
