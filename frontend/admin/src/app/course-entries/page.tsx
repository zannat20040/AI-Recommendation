"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { api, type UniversityOption } from "@/lib/api";
import { IconFileText, IconSearch } from "@/components/icons";
import { EmptyState } from "@/components/EmptyState";

// Deliberately its own top-level page, not nested under /universities/[id]
// -- see route-permissions.ts's own comment: nesting there would inherit
// the universities:read gate, defeating the whole point of course_entries
// being its own isolated permission. This is the real self-service entry
// point a future data-entry-only role (no universities:read at all) needs
// to reach a specific university's course data without ever touching the
// full university detail page.
export default function CourseEntriesPickerPage() {
  const [universities, setUniversities] = useState<UniversityOption[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");

  useEffect(() => {
    let cancelled = false;
    api
      .listUniversitiesForCourseEntries()
      .then((list) => {
        if (!cancelled) setUniversities(list);
      })
      .catch((exc) => {
        if (!cancelled) {
          setError(exc instanceof Error ? exc.message : String(exc));
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const filtered = useMemo(() => {
    if (!universities) return [];
    const query = search.trim().toLowerCase();
    if (!query) return universities;
    return universities.filter(
      (u) =>
        u.university_name.toLowerCase().includes(query) ||
        u.master_university_id.toLowerCase().includes(query),
    );
  }, [universities, search]);

  return (
    <div className="w-full max-w-4xl mx-auto pt-[clamp(18px,2.5vw,30px)] px-[clamp(16px,3vw,32px)] pb-18 flex flex-col gap-4.5">
      <div>
        <h1 className="font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
          Course Entries
        </h1>
        <p className="mt-1.5 max-w-[60ch] text-[13.5px] text-ink-muted">
          Pick a university to manage its course-wise PDF data sheets.
        </p>
      </div>

      <label className="relative block min-w-0">
        <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search by university name or id…"
          aria-label="Search universities"
          className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-4 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
        />
      </label>

      {error ? (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
          {error}
        </div>
      ) : universities === null ? (
        <p className="text-[13px] text-ink-muted">Loading…</p>
      ) : universities.length === 0 ? (
        <EmptyState
          icon={<IconFileText className="h-7 w-7" />}
          message="No universities exist yet. Add one from the Universities page first."
          actionLabel="Go to Universities"
          onAction={() => {
            window.location.href = "/";
          }}
        />
      ) : filtered.length === 0 ? (
        <div className="rounded-xl border border-dashed border-primary-border bg-surface px-6 py-11 text-center">
          <div className="font-display text-base font-semibold text-ink-strong">
            No universities match that search
          </div>
        </div>
      ) : (
        <section className="bg-white border border-line rounded-xl overflow-hidden">
          <div className="flex flex-col">
            {filtered.map((u, i) => (
              <Link
                key={u.master_university_id}
                href={`/course-entries/${u.master_university_id}`}
                className={`flex items-center gap-3 py-3.5 px-5 hover:bg-hover-subtle ${
                  i < filtered.length - 1 ? "border-b border-[#F2F4F8]" : ""
                }`}
              >
                <span className="flex h-9 w-9 flex-none items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <IconFileText className="h-4 w-4" />
                </span>
                <div className="flex-1 min-w-0">
                  <div className="text-[13.5px] font-semibold text-ink-strong text-pretty">
                    {u.university_name}
                  </div>
                  <div className="font-mono text-[11px] text-ink-subtle">
                    {u.master_university_id}
                  </div>
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
