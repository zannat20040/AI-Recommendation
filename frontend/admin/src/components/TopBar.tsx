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
  // More specific prefix first -- same ordering rule route-permissions.ts
  // already documents for its own prefix list, needed now that /settings
  // has two real sub-routes instead of one.
  if (pathname.startsWith("/settings/access-control")) return "Access control";
  if (pathname.startsWith("/settings/user-management")) return "User management";
  if (pathname.startsWith("/settings")) return "Settings";
  if (pathname.startsWith("/universities/")) return "";
  return "";
}

export function BreadcrumbProvider({ children }: { children: React.ReactNode }) {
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

  if (pathname === "/login" || pathname === "/reset-password") return null;

  const isAlumni = pathname?.startsWith("/alumni") || pathname?.startsWith("/records") || pathname?.startsWith("/leads") || pathname?.startsWith("/settings");

  return (
    <header
      style={{
        position: "sticky",
        top: 0,
        zIndex: 6,
        background: "rgba(255,255,255,0.86)",
        backdropFilter: "blur(10px)",
        borderBottom: "1px solid var(--color-line, #E4E7EF)",
        padding: "0 clamp(16px, 3vw, 32px)",
        height: "62px",
        display: "flex",
        alignItems: "center",
        gap: "16px",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "9px",
          minWidth: 0,
        }}
      >
        {isAlumni && (
          <a
            href="/"
            title="Back to universities"
            style={{
              display: "grid",
              placeItems: "center",
              width: "30px",
              height: "30px",
              flex: "0 0 auto",
              borderRadius: "7px",
              border: "1px solid #E4E7EF",
              background: "#fff",
              color: "#4A5567",
              textDecoration: "none",
            }}
            className="hover:bg-[#F1F3F8] hover:text-[#101B33]"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
          </a>
        )}
        <span
          style={{
            fontSize: "12.5px",
            color: "var(--color-ink-subtle, #9AA3B2)",
            whiteSpace: "nowrap",
          }}
        >
          Workspace
        </span>
        <span style={{ color: "#C7CDD9" }}>/</span>
        <span
          style={{
            fontSize: "13px",
            fontWeight: 600,
            color: "var(--color-ink, #101B33)",
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {crumb}
        </span>
      </div>
      <div style={{ flex: 1 }} />
      <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
        <button
          type="button"
          style={{
            position: "relative",
            background: "#fff",
            border: "1px solid var(--color-line, #E4E7EF)",
            borderRadius: "8px",
            width: "34px",
            height: "34px",
            display: "grid",
            placeItems: "center",
            cursor: "pointer",
            color: "var(--color-ink-nav, #4A5567)",
          }}
          className="hover:bg-[#F1F3F8]"
          aria-label="Notifications"
        >
          <IconBell className="h-[15px] w-[15px]" />
          <span
            style={{
              position: "absolute",
              top: "-3px",
              right: "-3px",
              width: "8px",
              height: "8px",
              borderRadius: "999px",
              background: "#E11D48",
              border: "2px solid #fff",
            }}
          />
        </button>
      </div>
    </header>
  );
}
