"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, type PurgeReport, type UniversitySummary } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import {
  CUTOVER_MAX_POLL_ATTEMPTS,
  SCRAPE_MAX_POLL_ATTEMPTS,
  formatElapsed,
  pollTaskUntilTerminal,
} from "@/lib/pollTask";
import { formatCutoverResult, formatPurgeResult, formatScrapeResult, type ResultTier } from "@/lib/taskReports";
import { IconPlus, IconUpload } from "@/components/icons";
import { EmptyState } from "@/components/EmptyState";
import { UniversityRow } from "@/components/universities/UniversityRow";
import { CreateUniversityCard } from "@/components/universities/CreateUniversityCard";
import { StatusBanner } from "@/components/universities/StatusBanner";
import { SearchFilterBar } from "@/components/universities/SearchFilterBar";
import { PaginationBar } from "@/components/universities/PaginationBar";
import { SkeletonUniversityRow } from "@/components/skeletons/Skeleton";

const PAGE_SIZE = 10;

function toTitleCase(value: string): string {
  return value
    .split(" ")
    .map((word) => (word ? word[0].toUpperCase() + word.slice(1).toLowerCase() : word))
    .join(" ");
}

export default function UniversitiesPage() {
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(
    null,
  );
  // "banner" not "toast" -- destructive-action confirmations go through the
  // shared confirmAction helper (which owns its own Sonner toast
  // internally); this is the unrelated, dismissible inline success/error
  // notice per the design reference.
  const [banner, setBanner] = useState<{ type: ResultTier; message: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  // Which async (polled) action busy's row is running -- lets the specific
  // clicked button show a spinner instead of every button in the row just
  // going flatly disabled. Clean up/Delete are synchronous and don't use this.
  const [busyAction, setBusyAction] = useState<"scrape" | "cutover" | null>(null);
  const [search, setSearch] = useState("");
  const [countryFilter, setCountryFilter] = useState("");
  const [onlyNeedsSyncRetry, setOnlyNeedsSyncRetry] = useState(false);
  const [sort, setSort] = useState<
    | "name"
    | "country"
    | "live"
    | "flagged"
    | "no_content"
    | "staged"
    | "needs_paste"
    | "missing_vectors"
  >("name");
  const [addOpen, setAddOpen] = useState(false);
  const [page, setPage] = useState(1);
  const searchInputRef = useRef<HTMLInputElement>(null);
  // Aborts any in-flight poll loop if this page unmounts (e.g. navigating
  // away mid-poll) so it never calls setState on a dead component.
  const abortRef = useRef<AbortController>(new AbortController());
  useEffect(() => {
    const controller = abortRef.current;
    return () => controller.abort();
  }, []);

  // Real "/" focus shortcut -- ignored while any input/select/textarea
  // already has focus (e.g. typing a literal "/" into a search query),
  // matching how the same shortcut behaves on most real admin tools.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      const typing = target?.tagName === "INPUT" || target?.tagName === "SELECT" || target?.tagName === "TEXTAREA";
      if (event.key === "/" && !typing) {
        event.preventDefault();
        searchInputRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const refresh = useCallback(async () => {
    try {
      setUniversities(await api.listUniversities());
      // only clear a STALE load error -- never stomp on a success banner an
      // action just set, since run() awaits this refresh() right after
      setBanner((prev) => (prev?.type === "error" ? null : prev));
    } catch {
      setBanner({
        type: "error",
        message: "We couldn't load the university list. Please try refreshing the page.",
      });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Country values are stored as free text (case as originally entered), so the
  // same real country can appear under more than one casing (e.g. a pre-existing
  // "united kingdom" row alongside newly-created "United Kingdom" ones — country
  // validation only normalizes going forward, existing rows are left as-is).
  // Dedupe case-insensitively for the dropdown; keep the lowercase form as the
  // filter key so either casing in the data matches it.
  const countryOptions = useMemo(() => {
    const byKey = new Map<string, string>();
    for (const u of universities ?? []) {
      if (!u.country) continue;
      const key = u.country.toLowerCase();
      if (!byKey.has(key)) byKey.set(key, toTitleCase(u.country));
    }
    return [...byKey.entries()]
      .map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }, [universities]);

  // Universities with at least one status='scraped'/pinecone_status='orphaned'
  // chunk -- exactly ChunksCard's own Retry Sync eligibility scope.
  const needsSyncRetryCount = useMemo(
    () => (universities ?? []).filter((u) => u.chunks.retryable_orphaned > 0).length,
    [universities],
  );

  const filteredUniversities = useMemo(() => {
    if (!universities) return null;
    const query = search.trim().toLowerCase();
    const filtered = universities.filter((u) => {
      const matchesSearch =
        query === "" ||
        u.university_name.toLowerCase().includes(query) ||
        u.master_university_id.toLowerCase().includes(query);
      const matchesCountry =
        countryFilter === "" || (u.country?.toLowerCase() ?? "") === countryFilter;
      const matchesSyncRetry = !onlyNeedsSyncRetry || u.chunks.retryable_orphaned > 0;
      // "no_content"/"staged"/"needs_paste" are real filters (hide everything that
      // doesn't match), not just a reorder -- the other 4 values below are
      // pure sorts and never hide anything. Both live in the same dropdown
      // (SearchFilterBar) since that's where the data team actually looks
      // for "what needs my attention" first.
      //
      // "no content" means genuinely nothing -- zero live chunks AND zero
      // staging chunks. chunks.scraped===0 alone was wrong (real bug,
      // 2026-10): a university mid-way through a scrape (chunks staged,
      // awaiting Publish) has real work in progress, not "no content".
      const matchesNoContent =
        sort !== "no_content" || (u.chunks.scraped === 0 && u.chunks.staging === 0);
      const matchesStaged = sort !== "staged" || u.chunks.staging > 0;
      const matchesNeedsPaste = sort !== "needs_paste" || u.pages_needing_paste > 0;
      // chunks.orphaned: any chunk (any status) whose Pinecone vector
      // doesn't currently match Postgres -- real request, 2026-10, so an
      // admin can directly see "does this university have a vector gap"
      // instead of opening each one. Broader than matchesSyncRetry above
      // (that pill is scoped to the narrower, Retry-Sync-actionable
      // status='scraped' subset); this is plain visibility.
      const matchesMissingVectors = sort !== "missing_vectors" || u.chunks.orphaned > 0;
      return (
        matchesSearch &&
        matchesCountry &&
        matchesSyncRetry &&
        matchesNoContent &&
        matchesStaged &&
        matchesNeedsPaste &&
        matchesMissingVectors
      );
    });
    const sorted = [...filtered];
    if (sort === "country") {
      sorted.sort((a, b) => (a.country ?? "").localeCompare(b.country ?? ""));
    } else if (sort === "live") {
      sorted.sort((a, b) => b.chunks.scraped - a.chunks.scraped);
    } else if (sort === "flagged") {
      sorted.sort((a, b) => b.chunks.flagged - a.chunks.flagged);
    } else if (sort === "staged") {
      sorted.sort((a, b) => b.chunks.staging - a.chunks.staging);
    } else if (sort === "needs_paste") {
      sorted.sort((a, b) => b.pages_needing_paste - a.pages_needing_paste);
    } else if (sort === "missing_vectors") {
      sorted.sort((a, b) => b.chunks.orphaned - a.chunks.orphaned);
    } else {
      sorted.sort((a, b) => a.university_name.localeCompare(b.university_name));
    }
    return sorted;
  }, [universities, search, countryFilter, sort, onlyNeedsSyncRetry]);

  // A new search/filter/sort result set invalidates whatever page the user
  // was on -- always land back on page 1 rather than risk showing an empty
  // page 4 of a now-3-page result.
  useEffect(() => {
    setPage(1);
  }, [search, countryFilter, sort, onlyNeedsSyncRetry]);

  const totalPages = Math.max(1, Math.ceil((filteredUniversities?.length ?? 0) / PAGE_SIZE));
  // Clamps without a render loop: only fires when the list shrinks out from
  // under the current page (e.g. deleting the last row on the last page),
  // never when it's already in range.
  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);
  const pageStart = (page - 1) * PAGE_SIZE;
  const paginatedUniversities = (filteredUniversities ?? []).slice(pageStart, pageStart + PAGE_SIZE);
  const pageFrom = (filteredUniversities?.length ?? 0) === 0 ? 0 : pageStart + 1;
  const pageTo = Math.min(pageStart + PAGE_SIZE, filteredUniversities?.length ?? 0);
  const pageNumbers = Array.from({ length: totalPages }, (_, i) => i + 1).filter(
    (n) => n === 1 || n === totalPages || Math.abs(n - page) <= 2,
  );

  // onSuccess computes the banner from the action's REAL response -- not a
  // static string -- so a synchronous action (Purge) that technically
  // "succeeds" but did nothing (or fails) can render as such. Kept generic
  // rather than assuming every caller wants a formatter: callers that don't
  // care about the response (e.g. Delete) just ignore the argument.
  async function run(
    id: string,
    actionLabel: string,
    action: () => Promise<unknown>,
    onSuccess: (result: unknown) => { type: ResultTier; message: string },
  ) {
    setBusy(id);
    setBanner(null);
    try {
      const result = await action();
      setBanner(onSuccess(result));
      await refresh();
    } catch (exc) {
      console.error(`${actionLabel} failed for ${id}:`, exc);
      // Delete/Purge block on a running scrape/cutover for the same
      // university -- that's a DIFFERENT task than this action's own, so
      // there's nothing of this action's to poll (unlike runTask's
      // scrape/cutover 409 handling, which watches the exact task that
      // conflicted). Real fix here is just naming how long it's been
      // running instead of a bare "couldn't" message -- the user retries
      // this action themselves once it's done.
      const startedText =
        exc instanceof ApiError && exc.taskId && exc.elapsedSeconds != null
          ? ` (it's been running for ${formatElapsed(exc.elapsedSeconds)})`
          : "";
      setBanner({
        type: "error",
        message:
          exc instanceof ApiError && exc.taskId
            ? `${exc.message}${startedText}. Try again once it finishes.`
            : `We couldn't ${actionLabel.toLowerCase()}. Please try again in a moment.`,
      });
    } finally {
      setBusy(null);
    }
  }

  // For Scrape/Cutover: enqueue, then poll the REAL Celery result to
  // completion before ever claiming success. Celery reaching a terminal
  // "success" state only means the task function didn't raise -- it says
  // nothing about whether the underlying operation actually did what it was
  // supposed to (e.g. cutover's own report.success can be false, "nothing
  // staged", while Celery's state is SUCCESS) -- `format()` is what decides
  // the banner type, from the report's own fields, never from Celery state.
  async function runTask(
    id: string,
    actionLabel: string,
    actionKind: "scrape" | "cutover",
    enqueue: () => Promise<{ task_id: string }>,
    maxAttempts: number,
    format: (result: unknown) => { tier: ResultTier; message: string },
  ) {
    setBusy(id);
    setBusyAction(actionKind);
    setBanner(null);
    try {
      const { task_id } = await enqueue();
      const outcome = await pollTaskUntilTerminal(task_id, maxAttempts, abortRef.current.signal);
      if (outcome.kind === "aborted") return; // page unmounted mid-poll -- nothing left to update
      if (outcome.kind === "success") {
        const { tier, message } = format(outcome.result);
        setBanner({ type: tier, message });
      } else if (outcome.kind === "failure") {
        setBanner({ type: "error", message: outcome.error });
      } else {
        setBanner({
          type: "pending",
          message: `${actionLabel} is taking longer than expected — it may still finish in the background.`,
        });
      }
      await refresh();
    } catch (exc) {
      // Real UX fix (2026-08-05): a lock conflict (409 -- a scrape/cutover for
      // this university is already running) used to surface as an opaque
      // "couldn't {action}" error with nothing else, indistinguishable from a
      // genuinely stuck run and no path to real resolution. The backend now
      // reports the in-flight task_id + how long it's been running, so this
      // watches THAT real task to completion instead of leaving the user at
      // a dead end -- the same success/failure banner they'd have gotten had
      // their own click been the one to enqueue it.
      if (exc instanceof ApiError && exc.taskId) {
        const startedText =
          exc.elapsedSeconds != null ? ` (started ${formatElapsed(exc.elapsedSeconds)})` : "";
        setBanner({
          type: "pending",
          message: `A ${actionKind} for this university is already running${startedText}. Watching it for you…`,
        });
        try {
          const outcome = await pollTaskUntilTerminal(exc.taskId, maxAttempts, abortRef.current.signal);
          if (outcome.kind === "aborted") return;
          if (outcome.kind === "success") {
            const { tier, message } = format(outcome.result);
            setBanner({ type: tier, message });
          } else if (outcome.kind === "failure") {
            setBanner({ type: "error", message: outcome.error });
          } else {
            setBanner({
              type: "pending",
              message: `The in-flight ${actionKind} is taking longer than expected — it may still finish in the background.`,
            });
          }
          await refresh();
        } catch (pollExc) {
          console.error(`watching in-flight ${actionKind} failed for ${id}:`, pollExc);
        }
        return;
      }
      console.error(`${actionLabel} failed for ${id}:`, exc);
      setBanner({
        type: "error",
        message: `We couldn't ${actionLabel.toLowerCase()}. Please try again in a moment.`,
      });
    } finally {
      setBusy(null);
      setBusyAction(null);
    }
  }

  return (
    <>
      <div className="w-full max-w-7xl mx-auto pt-[clamp(20px,3vw,34px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-5">
        <div>
          <div className="mb-[7px] flex items-center gap-2">
            <span className="h-[5px] w-[5px] shrink-0 rounded-full bg-brand" />
            <span className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.14em] text-brand">
              Recommendation engine
            </span>
          </div>
          <h1 className="font-display text-[clamp(24px,3vw,30px)] font-bold leading-[1.1] tracking-[-0.035em] text-ink-strong">
            Universities
          </h1>
          <p className="mt-[7px] max-w-[50ch] text-pretty text-[13.5px] text-ink-muted">
            Manage the university data students are matched against. Keep records fresh, publish
            changes to the matcher, and clear out flagged entries.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {/* Inert -- import_excel_universities.py is a one-off CLI script,
              not wired to any admin-panel route; no real bulk-import
              endpoint exists to call here. Styled as an exact gen-btn
              secondary/md (Genesis Button component), not guessed -- pulled
              from the component bundle's own CSS. */}
          <button
            type="button"
            className="inline-flex h-9.5 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-line bg-transparent px-4 font-sans text-[15px] font-medium text-ink-black outline-none transition hover:-translate-y-px hover:border-ink-placeholder hover:bg-hover-subtle focus-visible:shadow-(--shadow-focus-ring)"
          >
            <IconUpload className="h-4 w-4" />
            Import CSV
          </button>
          <button
            type="button"
            onClick={() => setAddOpen((v) => !v)}
            aria-expanded={addOpen}
            className="inline-flex h-9.5 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-transparent bg-primary px-4 font-sans text-[15px] font-medium text-white outline-none transition hover:-translate-y-px hover:bg-primary-hover hover:shadow-[0_4px_14px_rgba(23,53,110,0.30)] focus-visible:shadow-(--shadow-focus-ring)"
          >
            <IconPlus className="h-3.5 w-3.5" />
            Add a university
          </button>
        </div>
      </div>

      <StatusBanner banner={banner} onDismiss={() => setBanner(null)} />

      {needsSyncRetryCount > 0 && (
        <button
          type="button"
          onClick={() => setOnlyNeedsSyncRetry((v) => !v)}
          aria-pressed={onlyNeedsSyncRetry}
          className={`self-start inline-flex items-center gap-1.5 h-8 px-3 rounded-full border text-[12px] font-semibold cursor-pointer whitespace-nowrap ${
            onlyNeedsSyncRetry
              ? "border-status-red bg-status-red/15 text-status-red"
              : "border-status-red-line bg-status-red/10 text-status-red"
          }`}
        >
          {needsSyncRetryCount} {needsSyncRetryCount === 1 ? "university" : "universities"} need
          {needsSyncRetryCount === 1 ? "s" : ""} sync retry
        </button>
      )}

      {addOpen && (
        <CreateUniversityCard
          onCreated={async (name) => {
            setBanner({ type: "success", message: `${name} was added.` });
            setAddOpen(false);
            await refresh();
          }}
          onError={(detail) => {
            setBanner({ type: "error", message: detail });
          }}
          onCancel={() => setAddOpen(false)}
        />
      )}

      <SearchFilterBar
        search={search}
        onSearchChange={setSearch}
        searchInputRef={searchInputRef}
        countryFilter={countryFilter}
        onCountryFilterChange={setCountryFilter}
        countryOptions={countryOptions}
        sort={sort}
        onSortChange={setSort}
      />

      {universities === null ? (
        <ul className="flex flex-col gap-3.5 mb-5">
          {Array.from({ length: 6 }).map((_, i) => (
            <SkeletonUniversityRow key={i} />
          ))}
        </ul>
      ) : universities.length === 0 ? (
        <EmptyState
          icon={<IconPlus className="h-7 w-7" />}
          message="No universities yet. Add your first one to start matching students against it."
          actionLabel="Add a university"
          onAction={() => setAddOpen(true)}
        />
      ) : filteredUniversities && filteredUniversities.length === 0 ? (
        // Exact reference values for this specific empty state (dashed
        // border, no icon, no button -- unlike the zero-data EmptyState
        // above, which the reference has no equivalent scenario for).
        <div className="rounded-xl border border-dashed border-primary-border bg-surface px-6 py-11 text-center">
          <div className="font-display text-base font-semibold text-ink-strong">
            No universities match that search
          </div>
          <div className="mt-1.5 text-[13px] text-ink-faint">
            Try a different name, or clear the country filter.
          </div>
        </div>
      ) : (
        <ul className="flex flex-col gap-3.5 mb-5">
          {paginatedUniversities.map((u, index) => (
            <UniversityRow
              key={u.master_university_id}
              university={u}
              index={pageStart + index}
              busy={busy === u.master_university_id}
              busyAction={busy === u.master_university_id ? busyAction : null}
              onRefreshData={() =>
                runTask(
                  u.master_university_id,
                  "Get latest data",
                  "scrape",
                  () => api.scrape(u.master_university_id),
                  SCRAPE_MAX_POLL_ATTEMPTS,
                  formatScrapeResult,
                )
              }
              onPublishUpdates={() =>
                runTask(
                  u.master_university_id,
                  "Publish",
                  "cutover",
                  () => api.cutover(u.master_university_id),
                  CUTOVER_MAX_POLL_ATTEMPTS,
                  formatCutoverResult,
                )
              }
              onCleanUp={() =>
                confirmAction({
                  description: `Clean up old content for ${u.university_name}? Content that's already been replaced or removed will be permanently deleted. This can't be undone.`,
                  confirmLabel: "Clean up",
                  onConfirm: () =>
                    run(
                      u.master_university_id,
                      "clean up old content",
                      () => api.purge(u.master_university_id),
                      (result) => {
                        const { tier, message } = formatPurgeResult(result as PurgeReport);
                        return { type: tier, message };
                      },
                    ),
                })
              }
              onDelete={() =>
                confirmAction({
                  description: `Permanently delete ${u.university_name} and everything stored for it? This can't be undone.`,
                  confirmLabel: "Delete",
                  onConfirm: () =>
                    run(
                      u.master_university_id,
                      "delete this university",
                      () => api.deleteUniversity(u.master_university_id),
                      () => ({ type: "success", message: `${u.university_name} was deleted.` }),
                    ),
                })
              }
            />
          ))}
        </ul>
      )}
      </div>

      {/* Bottom pagination bar — sticky at viewport bottom with margin-top:auto
          to fill short-content cases, matching the reference's full-width
          treatment exactly. */}
      {universities !== null && filteredUniversities && filteredUniversities.length > 0 && (
        <PaginationBar
          pageFrom={pageFrom}
          pageTo={pageTo}
          total={filteredUniversities.length}
          page={page}
          totalPages={totalPages}
          pageNumbers={pageNumbers}
          onPageChange={setPage}
        />
      )}
    </>
  );
}
