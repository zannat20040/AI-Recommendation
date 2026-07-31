"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const NAV_LINKS = [
  { href: "/", label: "Universities" },
  { href: "/alumni", label: "Alumni" },
  { href: "/submissions", label: "Submissions" },
  { href: "/records", label: "Records" },
] as const;

export function SiteHeader() {
  const pathname = usePathname();

  return (
    <header className="border-b border-line">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-5 px-6 py-7">
        <div className="flex items-center gap-3.5">
          <span
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-[13px] bg-primary text-lg font-extrabold text-white"
            style={{ fontFamily: "var(--font-outfit), sans-serif" }}
          >
            S
          </span>
          <div>
            <div
              className="text-base font-bold tracking-tight text-white"
              style={{ fontFamily: "var(--font-outfit), sans-serif" }}
            >
              ShabujGlobal <span className="text-primary">Admin</span>
            </div>
            <div className="text-xs font-medium text-ink-muted">
              University Recommendation System
            </div>
          </div>
        </div>
        <nav className="flex gap-1 rounded-2xl bg-surface p-1.5">
          {NAV_LINKS.map((link) => {
            const active =
              link.href === "/" ? pathname === "/" : pathname?.startsWith(link.href) ?? false;
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`rounded-xl px-4.5 py-2.5 text-[13px] font-bold outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                  active ? "bg-primary text-white" : "text-ink-muted hover:text-white"
                }`}
              >
                {link.label}
              </Link>
            );
          })}
        </nav>
      </div>
    </header>
  );
}
