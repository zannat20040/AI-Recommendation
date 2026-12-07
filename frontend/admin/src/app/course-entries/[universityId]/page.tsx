"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type CourseEntry, type CourseEntryFields, type CourseEntryPage } from "@/lib/api";
import { ADMIN_PAGE_SIZE } from "@/lib/pagination";
import { confirmAction } from "@/lib/confirmAction";
import { PURGE_MAX_POLL_ATTEMPTS, pollTaskUntilTerminal } from "@/lib/pollTask";
import { formatPurgeResult } from "@/lib/taskReports";
import { useBreadcrumb } from "@/components/TopBar";
import {
  IconArrowLeft,
  IconChevronLeft,
  IconChevronRight,
  IconPlus,
  IconSearch,
} from "@/components/icons";
import { SmallButton } from "@/components/universities/SmallButton";
import { CourseEntryForm } from "@/components/universities/CourseEntryForm";
import { PAGE_CONTAINER, PAGE_TITLE } from "@/lib/ui";
import { EmptyBlock } from "@/components/EmptyBlock";
import { SkeletonList } from "@/components/skeletons/Skeleton";

function errorMessage(exc: unknown): string {
  return exc instanceof ApiError ? exc.message : exc instanceof Error ? exc.message : String(exc);
}

// The standalone /course-entries/{universityId} page -- deliberately its
// own top-level route (see the picker page's own comment), with an
// in-flow add/edit section (no modal/overlay) so minimizing the tab or
// switching away never risks losing focus/state the way a floating
// overlay could, and so a future course_entries-only role can reach a
// specific university's course data without ever needing universities:read.
//
// useSearchParams() requires a Suspense boundary in the App Router even
// for a fully client-rendered page -- this wrapper is that boundary, same
// convention reset-password/page.tsx already established.
export default function CourseEntriesForUniversityPage() {
  return (
    <Suspense fallback={null}>
      <CourseEntriesForUniversity />
    </Suspense>
  );
}

function CourseEntriesForUniversity() {
  const params = useParams<{ universityId: string }>();
  const universityId = params.universityId;
  const searchParams = useSearchParams();
  const router = useRouter();
  const { setCrumb } = useBreadcrumb();

  const [universityName, setUniversityName] = useState<string | null>(null);
  const [pageData, setPageData] = useState<CourseEntryPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [fetching, setFetching] = useState(false);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [editingEntry, setEditingEntry] = useState<CourseEntry | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [bulkPushProgress, setBulkPushProgress] = useState<{ done: number; total: number } | null>(
    null,
  );
  const [bulkDeleteProgress, setBulkDeleteProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);

  // A ref, so a refresh at the end of a long bulk action reloads the page the
  // admin is on now. The counter drops a slow answer that arrives late.
  const query = useRef({ page, search: debouncedSearch });
  query.current = { page, search: debouncedSearch };
  const latestRequest = useRef(0);

  const refresh = useCallback(async () => {
    const requestNumber = ++latestRequest.current;
    setFetching(true);
    try {
      const data = await api.listCourseEntriesPage(universityId, {
        ...query.current,
        pageSize: ADMIN_PAGE_SIZE,
      });
      if (requestNumber !== latestRequest.current) return;
      setPageData(data);
      // Deleting the last row of the last page leaves us past the end.
      if (data.page !== query.current.page) setPage(data.page);
    } catch (exc) {
      toast.error(`Couldn't load courses: ${errorMessage(exc)}`);
    } finally {
      if (requestNumber === latestRequest.current) {
        setLoading(false);
        setFetching(false);
      }
    }
  }, [universityId]);

  useEffect(() => {
    void refresh();
  }, [refresh, page, debouncedSearch]);

  // Wait for the typing to pause before asking the server to search.
  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedSearch(search);
      setPage(1);
    }, 300);
    return () => clearTimeout(t);
  }, [search]);

  // Lets the "Edit" link (below) be a real <a> -- ctrl/cmd-click or
  // middle-click opens the edit form in a new tab natively, since the
  // entry id round-trips through the URL instead of only living in
  // in-memory state. A plain click still does an in-page, same-tab
  // transition (this is the same route, so Next.js doesn't lose scroll
  // position) -- this effect is what actually opens the form once the id is
  // present, whichever way the id arrived. The entry is fetched by id because
  // it may not be on the page being shown.
  useEffect(() => {
    const editId = Number(searchParams.get("edit"));
    if (!editId || editingEntry?.id === editId) return;
    let cancelled = false;
    api
      .getCourseEntry(universityId, editId)
      .then((entry) => {
        if (!cancelled) openEditForm(entry);
      })
      .catch((exc) => toast.error(`Couldn't open that course: ${errorMessage(exc)}`));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- editingEntry is read, not a trigger; re-running on its own change would fight closeForm's own param clear
  }, [searchParams, universityId]);

  useEffect(() => {
    // The picker list is the only course_entries-gated source of a
    // university's name (UniversitySummary/getUniversity both require
    // universities:read) -- reused here rather than adding a second
    // single-university endpoint just for a page title.
    api
      .listUniversitiesForCourseEntries()
      .then((list) => {
        const match = list.find((u) => u.master_university_id === universityId);
        if (match) {
          setUniversityName(match.university_name);
          setCrumb(match.university_name);
        }
      })
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- setCrumb is stable (context setter); only universityId should re-trigger this
  }, [universityId]);

  const paginated = pageData?.items ?? [];
  const matchingIds = pageData?.matching_ids ?? [];
  const total = pageData?.total ?? 0;
  const totalPages = pageData?.total_pages ?? 1;
  const currentPage = pageData?.page ?? page;
  const pageFrom = total === 0 ? 0 : (currentPage - 1) * ADMIN_PAGE_SIZE + 1;
  const pageTo = Math.min(currentPage * ADMIN_PAGE_SIZE, total);

  // Names for a failure message; the course may be on another page.
  async function courseName(id: number): Promise<string> {
    try {
      return (await api.getCourseEntry(universityId, id)).course_name;
    } catch {
      return String(id);
    }
  }

  async function handleSubmit(fields: CourseEntryFields) {
    if (editingEntry) {
      await api.updateCourseEntry(universityId, editingEntry.id, fields);
      toast.success(`${fields.course_details.course_name} updated.`);
    } else {
      await api.createCourseEntry(universityId, fields);
      toast.success(`${fields.course_details.course_name} added.`);
    }
    closeForm();
    await refresh();
  }

  // Delete alone only FLAGS a pushed pdf_source removed (CLAUDE.md's
  // non-negotiable flag-then-Purge rule, never a direct hard delete) --
  // this follows up with a real Purge so a course delete genuinely leaves
  // no trace on the university detail page, not just "flagged and still
  // live until someone remembers to clean up." Soft-fails on its own: a
  // 409 (another scrape/cutover/purge already running) just means the
  // flagged source gets swept on that run, or the next manual Clean up.
  async function purgeFlaggedPdfSources() {
    try {
      const { task_id } = await api.purge(universityId);
      const outcome = await pollTaskUntilTerminal(task_id, PURGE_MAX_POLL_ATTEMPTS);
      if (outcome.kind === "success") {
        const { tier, message } = formatPurgeResult(outcome.result);
        if (tier === "error") toast.error(`Clean up: ${message}`);
        else toast.success(`Clean up: ${message}`);
      } else if (outcome.kind === "failure") {
        toast.error(`Clean up of the removed PDF failed: ${outcome.error}`);
      } else if (outcome.kind === "timeout") {
        toast.message(
          "Cleaning up the removed PDF is taking longer than expected -- it may still finish in the background.",
        );
      }
    } catch (exc) {
      toast.error(`Couldn't start clean up for the removed PDF: ${errorMessage(exc)}`);
    }
  }

  async function handleDelete(entry: CourseEntry) {
    setBusy(true);
    try {
      const { pdf_source_flagged } = await api.deleteCourseEntry(universityId, entry.id);
      toast.success(`${entry.course_name} deleted.`);
      await refresh();
      if (pdf_source_flagged) {
        toast.message("Cleaning up its removed PDF in the background…");
        void purgeFlaggedPdfSources();
      }
    } catch (exc) {
      toast.error(errorMessage(exc));
    } finally {
      setBusy(false);
    }
  }

  async function handleDismissRemoval(entry: CourseEntry) {
    setBusy(true);
    try {
      await api.dismissRemoval(universityId, entry.id);
      toast.success(`${entry.course_name} kept -- no longer flagged for removal.`);
      await refresh();
    } catch (exc) {
      toast.error(errorMessage(exc));
    } finally {
      setBusy(false);
    }
  }

  function toggleSelected(id: number) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleSelectAllFiltered() {
    setSelectedIds((prev) => {
      const allSelected = matchingIds.length > 0 && matchingIds.every((id) => prev.has(id));
      return allSelected ? new Set() : new Set(matchingIds);
    });
  }

  // Manual, admin-triggered push -- covers newly-added courses (never
  // auto-pushed, see CourseEntryForm/the update route's own auto-sync,
  // which only fires on an EDIT of an already-pushed course) and any
  // deliberate re-push. Scraping itself is left to the data team's own
  // pace via the existing per-PDF selective scrape (PdfsCard checkboxes)
  // -- this only gets the PDFs INTO that list, one real push per course,
  // sequential so a slow/failing one doesn't abort the rest.
  async function handleBulkPushToScrape() {
    const ids = [...selectedIds];
    if (ids.length === 0) return;
    setBusy(true);
    setBulkPushProgress({ done: 0, total: ids.length });
    let succeeded = 0;
    const failures: string[] = [];
    for (const id of ids) {
      try {
        await api.pushCourseToScrape(universityId, id);
        succeeded++;
      } catch (exc) {
        failures.push(`${await courseName(id)}: ${errorMessage(exc)}`);
      }
      setBulkPushProgress((prev) => (prev ? { ...prev, done: prev.done + 1 } : prev));
    }
    setBulkPushProgress(null);
    setBusy(false);
    setSelectedIds(new Set());
    if (failures.length === 0) {
      toast.success(
        `${succeeded} course${succeeded === 1 ? "" : "s"} pushed to the Upload PDF section.`,
      );
    } else {
      toast.error(
        `${succeeded} pushed, ${failures.length} failed: ${failures.slice(0, 3).join("; ")}${failures.length > 3 ? "…" : ""}`,
      );
    }
    await refresh();
  }

  // Bulk clean-up (2026-10, real request: a wrong/unfiltered CRM sync had
  // left 1200+/1300+ course entries on a couple of universities when only
  // a few hundred were actually intake-relevant) -- same real, permanent
  // per-entry delete the single "Delete" button already uses
  // (api.deleteCourseEntry), just looped sequentially so one failing row
  // doesn't abort the rest, same shape as handleBulkPushToScrape above.
  async function handleBulkDelete() {
    const ids = [...selectedIds];
    if (ids.length === 0) return;
    setBusy(true);
    setBulkDeleteProgress({ done: 0, total: ids.length });
    let succeeded = 0;
    let anyPdfSourceFlagged = false;
    const failures: string[] = [];
    for (const id of ids) {
      try {
        const { pdf_source_flagged } = await api.deleteCourseEntry(universityId, id);
        if (pdf_source_flagged) anyPdfSourceFlagged = true;
        succeeded++;
      } catch (exc) {
        failures.push(`${await courseName(id)}: ${errorMessage(exc)}`);
      }
      setBulkDeleteProgress((prev) => (prev ? { ...prev, done: prev.done + 1 } : prev));
    }
    setBulkDeleteProgress(null);
    setBusy(false);
    setSelectedIds(new Set());
    if (failures.length === 0) {
      toast.success(`${succeeded} course${succeeded === 1 ? "" : "s"} permanently deleted.`);
    } else {
      toast.error(
        `${succeeded} deleted, ${failures.length} failed: ${failures.slice(0, 3).join("; ")}${failures.length > 3 ? "…" : ""}`,
      );
    }
    await refresh();
    if (anyPdfSourceFlagged) {
      toast.message("Cleaning up removed PDF(s) in the background…");
      void purgeFlaggedPdfSources();
    }
  }

  function openAddForm() {
    setEditingEntry(null);
    setFormOpen(true);
    // Clears a lingering ?edit=<id> so the url-driven effect above doesn't
    // immediately reopen the edit form and fight this "Add" click.
    if (searchParams.get("edit")) {
      router.replace(`/course-entries/${universityId}`, { scroll: false });
    }
  }

  function openEditForm(entry: CourseEntry) {
    setEditingEntry(entry);
    setFormOpen(true);
  }

  function closeForm() {
    setFormOpen(false);
    setEditingEntry(null);
    if (searchParams.get("edit")) {
      router.replace(`/course-entries/${universityId}`, { scroll: false });
    }
  }

  return (
    <div className={PAGE_CONTAINER}>
      <Link
        href="/course-entries"
        className="self-start inline-flex items-center gap-1.75 bg-transparent border-0 p-0 font-sans text-[12.5px] font-semibold text-primary no-underline hover:text-[#0E2450]"
      >
        <IconArrowLeft className="h-[14px] w-[14px]" />
        Back to Course Entries
      </Link>

      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className={PAGE_TITLE}>
            {universityName ?? universityId}
          </h1>
          <p className="mt-1.5 max-w-[60ch] text-[13.5px] text-ink-muted">
            Course-wise PDF data sheets — a PDF is generated fresh, from current data, every
            download.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {formOpen && !editingEntry ? (
            <SmallButton
              label="Cancel"
              onClick={closeForm}
              disabled={busy}
              className="bg-white text-ink-nav border border-line"
            />
          ) : (
            <SmallButton
              label="Add course"
              icon={<IconPlus className="h-3 w-3" />}
              onClick={openAddForm}
              disabled={busy}
              className="bg-navy-deep text-white border border-transparent"
            />
          )}
        </div>
      </div>

      {formOpen && (
        <CourseEntryForm
          universityId={universityId}
          editingEntry={editingEntry}
          onSubmit={handleSubmit}
          onCancel={closeForm}
        />
      )}

      <section className="bg-white border border-line rounded-xl overflow-hidden">
        {loading ? (
          <SkeletonList />
        ) : (pageData?.total_all ?? 0) === 0 ? (
          <EmptyBlock title="No courses added yet" />
        ) : (
          <>
            <div className="py-3 px-5 border-b border-[#EEF0F5] flex flex-col gap-2.5">
              <label className="relative block min-w-0">
                <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
                <input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setPage(1);
                  }}
                  placeholder="Search by course name or degree level…"
                  aria-label="Search courses"
                  className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-4 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
                />
              </label>
              <div className="flex flex-wrap items-center gap-2.5">
                <label className="flex items-center gap-1.5 text-[12px] font-medium text-ink-muted cursor-pointer">
                  <input
                    type="checkbox"
                    checked={matchingIds.length > 0 && matchingIds.every((id) => selectedIds.has(id))}
                    onChange={toggleSelectAllFiltered}
                    className="h-3.5 w-3.5 accent-primary cursor-pointer"
                  />
                  Select all
                </label>
                {selectedIds.size > 0 && (
                  <SmallButton
                    label={
                      bulkPushProgress
                        ? `Uploading… (${bulkPushProgress.done}/${bulkPushProgress.total})`
                        : `Upload ${selectedIds.size} for scrape`
                    }
                    onClick={handleBulkPushToScrape}
                    disabled={busy}
                    className="bg-navy-deep text-white border border-transparent"
                  />
                )}
                {selectedIds.size > 0 && (
                  <SmallButton
                    label={
                      bulkDeleteProgress
                        ? `Deleting… (${bulkDeleteProgress.done}/${bulkDeleteProgress.total})`
                        : `Delete ${selectedIds.size} selected`
                    }
                    onClick={() =>
                      confirmAction({
                        description: `Permanently delete ${selectedIds.size} selected course${selectedIds.size === 1 ? "" : "s"}? This can't be undone.`,
                        confirmLabel: "Delete",
                        onConfirm: handleBulkDelete,
                      })
                    }
                    disabled={busy}
                    className="bg-white text-status-red border border-status-red-line"
                  />
                )}
              </div>
            </div>

            {total === 0 ? (
              <EmptyBlock title={`No courses match "${debouncedSearch}"`} />
            ) : (
              <div className={`flex flex-col transition-opacity ${fetching ? "opacity-60" : ""}`}>
                {paginated.map((entry, pi) => (
                  <div
                    key={entry.id}
                    className={`flex flex-wrap items-center gap-3 py-3 px-5 transition-colors hover:bg-hover-subtle ${pi < paginated.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
                  >
                    <input
                      type="checkbox"
                      checked={selectedIds.has(entry.id)}
                      onChange={() => toggleSelected(entry.id)}
                      aria-label={`Select ${entry.course_name}`}
                      className="h-3.5 w-3.5 flex-none accent-primary cursor-pointer"
                    />
                    <div className="flex-[1_1_260px] min-w-0">
                      <div className="flex flex-wrap items-center gap-2.25">
                        <span className="text-[13px] font-semibold text-ink-strong text-pretty">
                          {entry.course_name}
                        </span>
                        <span className="font-mono text-[11px] text-ink-subtle">
                          {entry.degree_level}
                        </span>
                        {entry.pushed_pdf_source_id && (
                          <span
                            className="inline-flex items-center rounded-full px-1.75 py-px text-[10px] font-semibold text-primary bg-primary/10"
                            title="Pushed to the Upload PDF section -- edits to this course auto-refresh and re-scrape it"
                          >
                            Live in search
                          </span>
                        )}
                        {entry.badge && (
                          <span
                            className={`inline-flex items-center rounded-full px-1.75 py-px text-[10px] font-semibold ${
                              entry.badge === "new"
                                ? "text-status-green bg-status-green-bg"
                                : "text-status-amber bg-status-amber-bg"
                            }`}
                            title={
                              entry.badge === "new"
                                ? "Never downloaded"
                                : "Edited since it was last downloaded"
                            }
                          >
                            {entry.badge === "new" ? "New" : "Updated"}
                          </span>
                        )}
                        {entry.pending_removal && (
                          <span
                            className="inline-flex items-center rounded-full px-1.75 py-px text-[10px] font-semibold text-status-red bg-status-red-bg"
                            title="The latest CRM sync no longer lists this course -- confirm by deleting, or dismiss if it's still real"
                          >
                            Missing from CRM
                          </span>
                        )}
                      </div>
                      <div className="mt-0.5 text-[12px] text-ink-faint">
                        £{entry.fields.fees.tuition_annual_gbp.toLocaleString()}/year ·{" "}
                        {entry.fields.course_details.campus}
                      </div>
                    </div>
                    {/* A real link (not a SmallButton/onClick) so ctrl/cmd-click
                        and middle-click open the edit form in a new tab
                        natively -- the "edit" query param is what the url-
                        driven effect above actually opens, a plain click
                        still lands on this same route/component. */}
                    <Link
                      href={`/course-entries/${universityId}?edit=${entry.id}`}
                      aria-disabled={busy}
                      className={`inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-[11.5px] font-semibold font-sans cursor-pointer bg-white text-ink-nav border border-line no-underline ${
                        busy ? "pointer-events-none opacity-50" : "opacity-100"
                      }`}
                    >
                      Edit
                    </Link>
                    {entry.pending_removal && (
                      <SmallButton
                        label="Dismiss"
                        onClick={() => handleDismissRemoval(entry)}
                        disabled={busy}
                        className="bg-white text-status-amber border border-status-amber-bg"
                      />
                    )}
                    <SmallButton
                      label="Delete"
                      onClick={() =>
                        confirmAction({
                          description: `Permanently delete ${entry.course_name}? This can't be undone.`,
                          confirmLabel: "Delete",
                          onConfirm: () => handleDelete(entry),
                        })
                      }
                      disabled={busy}
                      className="bg-white text-status-red border border-status-red-line"
                    />
                  </div>
                ))}
              </div>
            )}

            {total > 0 && (
              <div className="border-t border-line px-5 min-h-14 flex flex-wrap items-center justify-between gap-3">
                <div className="text-[12.5px] text-ink-faint whitespace-nowrap py-2">
                  Showing{" "}
                  <span className="font-mono font-semibold text-ink">
                    {pageFrom}–{pageTo}
                  </span>{" "}
                  of <span className="font-mono font-semibold text-ink">{total}</span>
                </div>
                <div className="flex flex-wrap items-center justify-end gap-1.5 py-2">
                  <button
                    type="button"
                    onClick={() => setPage(Math.max(1, currentPage - 1))}
                    disabled={currentPage <= 1}
                    className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
                  >
                    <IconChevronLeft className="h-3.25 w-3.25" />
                    Previous
                  </button>
                  <span className="font-mono text-xs font-semibold text-ink-nav px-1">
                    {currentPage} / {totalPages}
                  </span>
                  <button
                    type="button"
                    onClick={() => setPage(Math.min(totalPages, currentPage + 1))}
                    disabled={currentPage >= totalPages}
                    className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
                  >
                    Next
                    <IconChevronRight className="h-3.25 w-3.25" />
                  </button>
                </div>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
