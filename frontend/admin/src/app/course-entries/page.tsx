"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { api, type UniversityOption } from "@/lib/api";
import { IconChevronDown, IconFileText, IconSearch } from "@/components/icons";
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
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "completed" | "in_progress">("all");
  const [sortOrder, setSortOrder] = useState<"none" | "count_desc" | "count_asc">("none");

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
    const result = universities.filter((u) => {
      if (statusFilter === "completed" && !u.course_pdf_completed) return false;
      if (statusFilter === "in_progress" && u.course_pdf_completed) return false;
      if (!query) return true;
      return (
        u.university_name.toLowerCase().includes(query) ||
        u.master_university_id.toLowerCase().includes(query)
      );
    });
    if (sortOrder === "count_desc") {
      return [...result].sort((a, b) => b.course_entry_count - a.course_entry_count);
    }
    if (sortOrder === "count_asc") {
      return [...result].sort((a, b) => a.course_entry_count - b.course_entry_count);
    }
    return result;
  }, [universities, search, statusFilter, sortOrder]);

  // Counted off the full, unfiltered list -- so switching tabs doesn't
  // move the goalposts on what each tab's own count means.
  const statusCounts = useMemo(() => {
    if (!universities) return { all: 0, completed: 0, in_progress: 0 };
    const completed = universities.filter((u) => u.course_pdf_completed).length;
    return { all: universities.length, completed, in_progress: universities.length - completed };
  }, [universities]);

  // Optimistic update, reverted on failure -- shared, university-level
  // markers (not per-user), so what's on screen should track the
  // server's own value, not just this tab's click history.
  async function toggleCompleted(u: UniversityOption) {
    const next = !u.course_pdf_completed;
    setUniversities(
      (prev) =>
        prev &&
        prev.map((x) =>
          x.master_university_id === u.master_university_id
            ? { ...x, course_pdf_completed: next }
            : x,
        ),
    );
    setBusyId(u.master_university_id);
    setActionError(null);
    try {
      const result = await api.setCourseEntriesCompleted(u.master_university_id, next);
      setUniversities(
        (prev) =>
          prev &&
          prev.map((x) =>
            x.master_university_id === u.master_university_id
              ? {
                  ...x,
                  course_pdf_completed: result.completed,
                  course_pdf_downloaded: result.downloaded,
                }
              : x,
          ),
      );
    } catch (exc) {
      setUniversities(
        (prev) =>
          prev &&
          prev.map((x) =>
            x.master_university_id === u.master_university_id
              ? { ...x, course_pdf_completed: u.course_pdf_completed }
              : x,
          ),
      );
      setActionError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusyId(null);
    }
  }

  async function toggleDownloaded(u: UniversityOption) {
    const next = !u.course_pdf_downloaded;
    setUniversities(
      (prev) =>
        prev &&
        prev.map((x) =>
          x.master_university_id === u.master_university_id
            ? { ...x, course_pdf_downloaded: next }
            : x,
        ),
    );
    setBusyId(u.master_university_id);
    setActionError(null);
    try {
      const result = await api.setCourseEntriesDownloaded(u.master_university_id, next);
      setUniversities(
        (prev) =>
          prev &&
          prev.map((x) =>
            x.master_university_id === u.master_university_id
              ? {
                  ...x,
                  course_pdf_completed: result.completed,
                  course_pdf_downloaded: result.downloaded,
                }
              : x,
          ),
      );
    } catch (exc) {
      setUniversities(
        (prev) =>
          prev &&
          prev.map((x) =>
            x.master_university_id === u.master_university_id
              ? { ...x, course_pdf_downloaded: u.course_pdf_downloaded }
              : x,
          ),
      );
      setActionError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusyId(null);
    }
  }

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

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Filter by status">
          {(
            [
              { key: "all", label: "All" },
              { key: "completed", label: "Completed" },
              { key: "in_progress", label: "In Progress" },
            ] as const
          ).map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={statusFilter === tab.key}
              onClick={() => setStatusFilter(tab.key)}
              className={`inline-flex items-center gap-1.5 h-8 px-3 rounded-full text-[12.5px] font-semibold outline-none transition focus-visible:ring-2 focus-visible:ring-primary ${
                statusFilter === tab.key
                  ? "bg-navy-deep text-white"
                  : "bg-surface text-ink-nav border border-line hover:bg-hover-subtle"
              }`}
            >
              {tab.label}
              <span
                className={`font-mono text-[11px] ${statusFilter === tab.key ? "text-white/70" : "text-ink-subtle"}`}
              >
                {statusCounts[tab.key]}
              </span>
            </button>
          ))}
        </div>

        <span className="relative inline-block min-w-45">
          <select
            value={sortOrder}
            onChange={(e) => setSortOrder(e.target.value as typeof sortOrder)}
            aria-label="Sort by course count"
            className="h-8 w-full appearance-none rounded-full border border-line bg-surface pl-3.5 pr-9 text-[12.5px] font-semibold text-ink-nav outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          >
            <option value="none">Sort: default</option>
            <option value="count_desc">Count: high to low</option>
            <option value="count_asc">Count: low to high</option>
          </select>
          <IconChevronDown className="pointer-events-none absolute right-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
        </span>
      </div>

      {actionError && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
          {actionError}
        </div>
      )}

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
            No universities match the current search/filter
          </div>
        </div>
      ) : (
        <section className="bg-white border border-line rounded-xl overflow-hidden">
          <div className="flex flex-col">
            {filtered.map((u, i) => (
              <div
                key={u.master_university_id}
                className={`flex items-center gap-3 py-3.5 px-5 ${
                  i < filtered.length - 1 ? "border-b border-[#F2F4F8]" : ""
                }`}
              >
                <Link
                  href={`/course-entries/${u.master_university_id}`}
                  className="flex flex-1 min-w-0 items-center gap-3 rounded-sm hover:bg-hover-subtle -m-1.5 p-1.5"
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

                <span
                  className="inline-flex flex-none items-center gap-1 rounded-full border border-line bg-surface px-2.25 py-0.75 font-mono text-[11px] font-semibold text-ink-nav"
                  title={`${u.course_entry_count} course${u.course_entry_count === 1 ? "" : "s"} added`}
                >
                  {u.course_entry_count}
                </span>

                <button
                  type="button"
                  onClick={() => toggleCompleted(u)}
                  disabled={busyId === u.master_university_id}
                  className={`inline-flex flex-none items-center gap-1.25 text-[11px] font-semibold whitespace-nowrap rounded-full py-0.75 px-2.25 outline-none transition disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${
                    u.course_pdf_completed
                      ? "text-status-green bg-status-green-bg focus-visible:ring-status-green"
                      : "text-status-amber bg-status-amber-bg focus-visible:ring-status-amber"
                  }`}
                  title={u.course_pdf_completed ? "Mark as in progress" : "Mark as completed"}
                >
                  <span
                    className={`h-1.25 w-1.25 rounded-full ${
                      u.course_pdf_completed ? "bg-status-green-dot" : "bg-status-amber"
                    }`}
                  />
                  {u.course_pdf_completed ? "Completed" : "In Progress"}
                </button>

                <label className="flex flex-none items-center gap-1.5 text-[11.5px] font-medium text-ink-muted cursor-pointer">
                  <input
                    type="checkbox"
                    checked={u.course_pdf_downloaded}
                    disabled={busyId === u.master_university_id}
                    onChange={() => toggleDownloaded(u)}
                    className="h-4 w-4 accent-primary cursor-pointer disabled:opacity-50"
                  />
                  Downloaded
                </label>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
