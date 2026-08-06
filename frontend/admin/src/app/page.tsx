"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { z } from "zod";
import { ApiError, api, type PurgeReport, type UniversitySummary } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { validateCountry } from "@/lib/countries";
import {
  CUTOVER_MAX_POLL_ATTEMPTS,
  SCRAPE_MAX_POLL_ATTEMPTS,
  formatElapsed,
  pollTaskUntilTerminal,
} from "@/lib/pollTask";
import { formatCutoverResult, formatPurgeResult, formatScrapeResult, type ResultTier } from "@/lib/taskReports";
import {
  IconRefresh,
  IconPublish,
  IconCleanUp,
  IconTrash,
  IconSearch,
  IconPlus,
  IconCheck,
  IconAlert,
  IconX,
  IconUpload,
  IconChevronLeft,
  IconChevronRight,
  IconChevronDown,
} from "@/components/icons";

const PAGE_SIZE = 8;

const CreateUniversityForm = z.object({
  university_name: z
    .string()
    .trim()
    .min(1, "University name is required")
    .max(255, "University name must be 255 characters or fewer"),
  master_university_id: z
    .string()
    .trim()
    .max(50, "Id must be 50 characters or fewer")
    .regex(/^[a-z0-9][a-z0-9-]*$/i, "Id may only contain letters, digits and dashes")
    .optional()
    .or(z.literal("")),
  country: z
    .string()
    .trim()
    .max(100, "Country must be 100 characters or fewer")
    .optional()
    .or(z.literal(""))
    .transform((value, ctx) => {
      if (!value) return value;
      const result = validateCountry(value);
      if (!result.ok) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: `"${value}" is not a recognized country name`,
        });
        return z.NEVER;
      }
      return result.name;
    }),
});

function toTitleCase(value: string): string {
  return value
    .split(" ")
    .map((word) => (word ? word[0].toUpperCase() + word.slice(1).toLowerCase() : word))
    .join(" ");
}

// Match the reference design's row badge treatment exactly:
// - Green "N live" pill (counting scraped/live chunks)
// - Teal "N staging" pill (awaiting cutover) -- restored 2026-08-06, see
//   below
// - Amber "N flagged" pill (only shown when flagged > 0)
// - Pink/red "N purge retry" pill -- restored 2026-08-06, see below
// - Source chips: "WEB N" (active URLs) and "PDF N" (active PDFs)
//
// staging/purge-retry were dropped from this row in the manual UI edit
// along with superseded/orphaned -- the user asked for these two back
// specifically (superseded/orphaned stay detail-page-only, a deliberate
// choice). Colors are the exact same values the detail page's own
// CHUNK_TILES already uses for these two states (universities/[id]/page.tsx)
// -- reused here, not reinvented, so the two pages can never show a
// different color for the same real status.
function chunkCountItems(u: UniversitySummary) {
  const items: { count: number; label: string; dotColor: string; style: Record<string, string> }[] = [];

  const liveCount = u.chunks.scraped;
  if (liveCount > 0) {
    items.push({
      count: liveCount,
      label: " live",
      dotColor: "#10B981",
      style: {
        color: "#0F7A5A",
        background: "rgba(16,185,129,0.10)",
        borderRadius: "999px",
        padding: "3px 9px",
      },
    });
  }

  if (u.chunks.staging > 0) {
    items.push({
      count: u.chunks.staging,
      label: " staging",
      dotColor: "#0D9488",
      style: {
        color: "#0D9488",
        background: "rgba(13,148,136,0.10)",
        borderRadius: "999px",
        padding: "3px 9px",
      },
    });
  }

  if (u.chunks.flagged > 0) {
    items.push({
      count: u.chunks.flagged,
      label: " flagged",
      dotColor: "#F59E0B",
      style: {
        color: "#96620A",
        background: "rgba(245,158,11,0.13)",
        borderRadius: "999px",
        padding: "3px 9px",
      },
    });
  }

  if (u.chunks.purge_failed > 0) {
    items.push({
      count: u.chunks.purge_failed,
      label: " purge retry",
      dotColor: "#DB2777",
      style: {
        color: "#E11D48",
        background: "rgba(219,39,119,0.10)",
        borderRadius: "999px",
        padding: "3px 9px",
      },
    });
  }

  if (u.active_urls > 0) {
    items.push({
      count: u.active_urls,
      label: "WEB ",
      dotColor: "", // chips render no dot -- see isStatusPill below
      style: {
        color: "#2563C9",
        background: "rgba(37,99,201,0.10)",
        borderRadius: "4px",
        padding: "3px 6px",
      },
    });
  }

  if (u.active_pdfs > 0) {
    items.push({
      count: u.active_pdfs,
      label: "PDF ",
      dotColor: "",
      style: {
        color: "#DB2777",
        background: "rgba(219,39,119,0.10)",
        borderRadius: "4px",
        padding: "3px 6px",
      },
    });
  }

  return items;
}

function ContentSummary({ university: u }: { university: UniversitySummary }) {
  const items = chunkCountItems(u);
  if (items.length === 0) {
    return (
      <span style={{ display: "inline-flex", alignItems: "center", gap: "5px", fontSize: "11px", fontWeight: 600, color: "#E11D48", background: "rgba(225,29,72,.06)", borderRadius: "999px", padding: "3px 9px", whiteSpace: "nowrap" }}>
        No content yet
      </span>
    );
  }
  // Status pills (live/staging/flagged/purge-retry) carry a colored dot and
  // use the body font; source chips (WEB/PDF) don't have a dot and use mono
  // -- distinguished by dotColor being set, not by re-deriving it from the
  // label text (which only worked while there were exactly 2 status pills).
  const isStatusPill = (item: (typeof items)[number]) => item.dotColor !== "";
  return (
    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "7px" }}>
      {items.map((item) => (
        <span
          key={item.label}
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: "5px",
            fontSize: "11.5px",
            fontWeight: 600,
            whiteSpace: "nowrap",
            fontFamily: isStatusPill(item) ? "var(--font-sans)" : "var(--font-mono)",
            letterSpacing: isStatusPill(item) ? undefined : "0.04em",
            ...item.style,
          }}
        >
          {isStatusPill(item) && (
            <span
              style={{
                width: "5px",
                height: "5px",
                borderRadius: "999px",
                background: item.dotColor,
              }}
            />
          )}
          {item.label === "WEB " || item.label === "PDF " ? (
            <>{item.label}{item.count}</>
          ) : (
            <>{item.count}{item.label}</>
          )}
        </span>
      ))}
    </div>
  );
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
  const [sort, setSort] = useState<"name" | "country" | "live" | "flagged">("name");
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
      return matchesSearch && matchesCountry;
    });
    const sorted = [...filtered];
    if (sort === "country") {
      sorted.sort((a, b) => (a.country ?? "").localeCompare(b.country ?? ""));
    } else if (sort === "live") {
      sorted.sort((a, b) => b.chunks.scraped - a.chunks.scraped);
    } else if (sort === "flagged") {
      sorted.sort((a, b) => b.chunks.flagged - a.chunks.flagged);
    } else {
      sorted.sort((a, b) => a.university_name.localeCompare(b.university_name));
    }
    return sorted;
  }, [universities, search, countryFilter, sort]);

  // A new search/filter/sort result set invalidates whatever page the user
  // was on -- always land back on page 1 rather than risk showing an empty
  // page 4 of a now-3-page result.
  useEffect(() => {
    setPage(1);
  }, [search, countryFilter, sort]);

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
      <div
        style={{
          width: "100%",
          maxWidth: "1280px",
          margin: "0 auto",
          padding: "clamp(20px, 3vw, 34px) clamp(16px, 3vw, 32px) 96px",
          display: "flex",
          flexDirection: "column",
          gap: "20px",
        }}
      >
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

      {banner && (
        <div
          className={`flex items-center gap-3 rounded-2xl border px-4.5 py-3.5 ${
            banner.type === "success"
              ? "border-brand/30 bg-brand/10 text-brand-tint"
              : banner.type === "pending"
                ? "border-health-amber/30 bg-health-amber/10 text-health-amber"
                : "border-status-red/30 bg-status-red/10 text-status-red-tint"
          }`}
        >
          <span
            className={`flex h-6.5 w-6.5 shrink-0 items-center justify-center rounded-full ${
              banner.type === "success"
                ? "bg-brand/20"
                : banner.type === "pending"
                  ? "bg-health-amber/20"
                  : "bg-status-red/20"
            }`}
          >
            {banner.type === "success" ? (
              <IconCheck className="h-3.5 w-3.5" />
            ) : (
              <IconAlert className="h-3.5 w-3.5" />
            )}
          </span>
          <span className="text-sm font-semibold">{banner.message}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            aria-label="Dismiss"
            className="ml-auto flex h-6 w-6 shrink-0 items-center justify-center rounded-lg opacity-60 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-current"
          >
            <IconX className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {addOpen && (
        <CreateUniversityCard
          onCreated={async (name, id) => {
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

      <div className="flex flex-wrap items-center gap-3">
        {/* Exact gen-search (SearchBar) values from the component bundle:
            44px tall, 12px radius, 14px side padding, 12px internal gap.
            Kept as a relative/absolute layout (not the component's own flex
            row) since that's this project's existing input-with-adornments
            pattern -- the visual result is identical either way. */}
        <label
          className="relative flex-1"
          style={{ minWidth: 0, flex: "1 1 260px" }}
        >
          <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
          <input
            ref={searchInputRef}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by name or id…"
            aria-label="Search universities"
            className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-11 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          <kbd className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 rounded-sm border border-line bg-hover-subtle px-1.5 py-0.5 font-mono text-xs text-ink-placeholder">
            /
          </kbd>
        </label>
        {/* Exact gen-select values: appearance:none + a custom absolutely-
            positioned chevron (14px, --text-muted), not the browser's own
            native arrow -- the reference wants one consistent chevron glyph
            across browsers, not each OS's default. */}
        <span className="relative inline-block flex-none" style={{ minWidth: "140px", flex: "0 1 190px" }}>
          <select
            value={countryFilter}
            onChange={(e) => setCountryFilter(e.target.value)}
            aria-label="Filter by country"
            className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          >
            <option value="">All countries</option>
            {countryOptions.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
          <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
        </span>
        <span className="relative inline-block flex-none" style={{ minWidth: "140px", flex: "0 1 190px" }}>
          <select
            value={sort}
            onChange={(e) => setSort(e.target.value as typeof sort)}
            aria-label="Sort universities"
            className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          >
            <option value="name">Sort: name (A–Z)</option>
            <option value="country">Sort: country</option>
            <option value="live">Sort: most live records</option>
            <option value="flagged">Sort: most flagged</option>
          </select>
          <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
        </span>
       
      </div>

      {universities === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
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
        <div
          style={{
            position: "sticky",
            bottom: 0,
            zIndex: 7,
            background: "rgba(255,255,255,0.9)",
            backdropFilter: "blur(10px)",
            borderTop: "1px solid var(--color-line, #E4E7EF)",
            padding: "0 clamp(16px, 3vw, 32px)",
            minHeight: "56px",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
            marginTop: "auto",
          }}
        >
          <div
            style={{
              fontSize: "12.5px",
              color: "#7D8799",
              whiteSpace: "nowrap",
              padding: "8px 0",
            }}
          >
            Showing{" "}
            <span style={{ fontFamily: "var(--font-mono)", fontWeight: 600, color: "#101B33" }}>
              {pageFrom}–{pageTo}
            </span>{" "}
            of{" "}
            <span style={{ fontFamily: "var(--font-mono)", fontWeight: 600, color: "#101B33" }}>
              {filteredUniversities.length}
            </span>
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "flex-end", gap: "6px", padding: "8px 0" }}>
            <button
              type="button"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1}
              className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
            >
              <IconChevronLeft className="h-3.25 w-3.25" />
              Previous
            </button>
            {pageNumbers.map((n, i) => (
              <span key={n} className="flex items-center gap-1.5">
                {i > 0 && n - pageNumbers[i - 1] > 1 && (
                  <span className="px-1 text-xs text-ink-subtle">…</span>
                )}
                <button
                  type="button"
                  onClick={() => setPage(n)}
                  aria-current={n === page ? "page" : undefined}
                  className={`flex h-8 min-w-8 items-center justify-center rounded-[7px] border font-mono text-xs font-semibold ${
                    n === page
                      ? "border-primary bg-primary text-white"
                      : "border-line bg-surface text-ink-nav hover:bg-hover-subtle"
                  }`}
                >
                  {n}
                </button>
              </span>
            ))}
            <button
              type="button"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages}
              className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
            >
              Next
              <IconChevronRight className="h-3.25 w-3.25" />
            </button>
          </div>
        </div>
      )}
    </>
  );
}

function EmptyState({
  icon,
  message,
  actionLabel,
  onAction,
}: {
  icon: React.ReactNode;
  message: string;
  actionLabel: string;
  onAction: () => void;
}) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-2xl bg-surface px-6 py-16 text-center">
      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-primary/10 text-primary">
        {icon}
      </span>
      <p className="max-w-sm text-sm font-medium text-ink-muted">{message}</p>
      <button
        type="button"
        onClick={onAction}
        className="flex items-center gap-1.5 rounded-2xl bg-primary px-5 py-3 text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
      >
        {actionLabel}
      </button>
    </div>
  );
}

// Purely decorative row-position marker -- not tied to any real field, just
// the row's position in the current filtered list. Exact reference values:
// its mock-data generator's own `const ACCENTS = [...]`, cycled by
// `ACCENTS[i % ACCENTS.length]` as the badge's text color, with the same
// hex at 10% opacity as its background (`tintOf(accent, 0.1)`) -- not
// guessed, pulled straight from the reference's own script block. Inline
// style (not a Tailwind class) since the color is picked at runtime from
// this array -- an arbitrary-value class built from a template string
// wouldn't be in Tailwind's statically-scanned class list.
const INDEX_ACCENTS = ["#2563c9", "#0d9488", "#7c3aed", "#db2777", "#c2810b", "#0e7490"] as const;

function hexToRgba(hex: string, alpha: number): string {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function UniversityRow({
  university: u,
  index,
  busy,
  busyAction,
  onRefreshData,
  onPublishUpdates,
  onCleanUp,
  onDelete,
}: {
  university: UniversitySummary;
  index: number;
  busy: boolean;
  busyAction: "scrape" | "cutover" | null;
  onRefreshData: () => void;
  onPublishUpdates: () => void;
  onCleanUp: () => void;
  onDelete: () => void;
}) {
  // Gates for the two zero-count states: no point letting staff hit an
  // action that has nothing to act on (a cutover with 0 staged chunks, a
  // purge with nothing flagged/superseded/orphaned/purge-failed) -- combined
  // with the existing busy gate, never replacing it.
  const nothingToPublish = u.chunks.staging === 0;
  const nothingToCleanUp =
    u.chunks.flagged + u.chunks.superseded + u.chunks.orphaned + u.chunks.purge_failed === 0;

  const accent = INDEX_ACCENTS[index % INDEX_ACCENTS.length];

  return (
    <li className="flex flex-wrap items-center gap-4 rounded-xl border border-line bg-surface px-4.5 py-3.75 transition duration-200 ease-[cubic-bezier(.16,1,.3,1)] hover:-translate-y-0.5 hover:border-primary-border hover:shadow-[0_8px_30px_rgba(12,23,48,0.08)]">
      <span
        aria-hidden="true"
        style={{ color: accent, backgroundColor: hexToRgba(accent, 0.1) }}
        className="flex h-9.5 w-9.5 shrink-0 items-center justify-center rounded-badge font-mono text-xs font-semibold"
      >
        {String(index + 1).padStart(2, "0")}
      </span>
      <div className="flex-1" style={{ minWidth: "140px", flex: "1 1 220px" }}>
        <Link
          href={`/universities/${u.master_university_id}`}
          className="rounded-sm font-display text-[15px] font-semibold tracking-[-0.015em] text-ink-strong outline-none hover:text-primary focus-visible:ring-2 focus-visible:ring-primary"
        >
          {u.university_name}
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-ink-muted">
          <span>{u.country ?? "Country not set"}</span>
          <span aria-hidden="true" className="text-[#d3d9e4]">
            /
          </span>
          <span className="font-mono text-[11.5px] text-ink-subtle">{u.master_university_id}</span>
        </div>
      </div>

      <div className="flex-1 flex flex-col gap-1.5" style={{ minWidth: "140px", flex: "1 1 230px" }}>
        <ContentSummary university={u} />
        {u.delta_check_failed && (
          <span className="text-xs font-medium text-status-red">
            Couldn&apos;t check for updates last time
          </span>
        )}
        {!u.delta_check_failed && u.pending_field_count > 0 && (
          <span className="text-xs font-semibold text-health-amber">
            {u.pending_field_count} update{u.pending_field_count === 1 ? "" : "s"} ready for
            review
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <IconActionButton
          label="Get latest data"
          loadingLabel="Refreshing…"
          icon={<IconRefresh />}
          disabled={busy}
          loading={busyAction === "scrape"}
          onClick={onRefreshData}
          severity="info"
        />
        <IconActionButton
          label="Publish"
          loadingLabel="Publishing…"
          icon={<IconPublish />}
          disabled={busy || nothingToPublish}
          disabledReason={nothingToPublish ? "Nothing staged to publish" : undefined}
          loading={busyAction === "cutover"}
          onClick={onPublishUpdates}
          severity="primary"
        />
        <IconActionButton
          label="Clean up"
          icon={<IconCleanUp />}
          disabled={busy || nothingToCleanUp}
          disabledReason={nothingToCleanUp ? "Nothing to clean up" : undefined}
          onClick={onCleanUp}
          severity={nothingToCleanUp ? "neutral" : "caution"}
        />
        <SquareIconButton label="Delete" icon={<IconTrash />} disabled={busy} onClick={onDelete} />
      </div>
    </li>
  );
}

// Four distinct treatments, matching the design reference exactly -- these
// are not interchangeable severities, they read as four different kinds of
// action: "info" (Get latest data) is a routine, reversible background job;
// "primary" (Publish) is the main affirmative action so it's the one solid
// fill. Clean up is genuinely DYNAMIC in the reference's own script
// (`cleanBg`/`cleanBorder`/`cleanColor`, keyed off whether the row actually
// has anything flagged) -- "neutral" when there's nothing to clean up,
// "caution" (its exact amber values) only when there is. "destructive"
// (Delete) has no text treatment here since it renders as an icon-only
// square via SquareIconButton below.
const ACTION_BUTTON_CLASSES = {
  info: "border-primary-border bg-surface text-primary hover:bg-[#eef2fb] hover:border-[#b9c7e6] focus-visible:ring-primary",
  primary: "border-transparent bg-navy-deep text-white hover:bg-primary hover:shadow-[0_4px_12px_rgba(15,36,80,0.28)] focus-visible:ring-primary",
  neutral: "border-line bg-surface text-ink-nav hover:bg-hover-subtle focus-visible:ring-primary",
  caution: "border-[#f2d08a] bg-health-amber/12 text-status-amber hover:brightness-95 focus-visible:ring-health-amber",
} as const;

function IconActionButton({
  label,
  loadingLabel,
  icon,
  onClick,
  disabled,
  disabledReason,
  loading,
  severity,
}: {
  label: string;
  loadingLabel?: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  disabledReason?: string;
  loading?: boolean;
  severity: keyof typeof ACTION_BUTTON_CLASSES;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={loading ? (loadingLabel ?? label) : disabled && disabledReason ? disabledReason : label}
      className={`flex h-8 items-center gap-1.5 rounded-md border px-2.75 font-sans text-xs font-semibold outline-none transition disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${ACTION_BUTTON_CLASSES[severity]}`}
    >
      {loading ? (
        <span
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current"
        />
      ) : (
        icon
      )}
      <span className="hidden sm:inline">{loading ? (loadingLabel ?? label) : label}</span>
    </button>
  );
}

// Delete is the one truly irreversible action on this row -- the reference
// renders it as a fixed-size square icon button with no text label at any
// width, distinct from the other three (which always pair icon + label).
function SquareIconButton({
  label,
  icon,
  onClick,
  disabled,
}: {
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-status-red-line bg-surface text-status-red outline-none transition hover:bg-status-red/6 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-status-red focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
    >
      {icon}
    </button>
  );
}

function CreateUniversityCard({
  onCreated,
  onError,
  onCancel,
}: {
  onCreated: (name: string, id: string) => Promise<void>;
  onError: (detail: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [country, setCountry] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [creating, setCreating] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const parsed = CreateUniversityForm.safeParse({
      university_name: name,
      master_university_id: id,
      country,
    });
    if (!parsed.success) {
      const errors: Record<string, string> = {};
      for (const issue of parsed.error.issues) {
        errors[String(issue.path[0])] = issue.message;
      }
      setFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    setCreating(true);
    try {
      const created = await api.createUniversity(
        parsed.data.university_name,
        parsed.data.master_university_id || undefined,
        parsed.data.country || undefined,
      );
      setName("");
      setId("");
      setCountry("");
      await onCreated(created.university_name, created.master_university_id);
    } catch (exc) {
      console.error("Create university failed:", exc);
      onError("We couldn't add this university. Please check the details and try again.");
    } finally {
      setCreating(false);
    }
  }

  return (
    <form onSubmit={submit} className="overflow-hidden rounded-xl border border-primary-border bg-surface" noValidate>
      {/* Exact values from the reference HTML's inline styles (not the
          gen-btn/gen-input component bundle -- this banner is hand-styled
          in the source, not a component instance). #0F2450 is a third,
          deeper navy the reference uses only here and on the row Publish
          button -- --color-navy-deep. */}
      <div className="flex items-center gap-2.25 bg-navy-deep px-4.5 py-2.75">
        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#4ade80]" />
        <span className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.14em] text-[#c8d6f2]">
          New record
        </span>
        <span className="ml-auto text-[11.5px] text-[#8fa3cc]">Publishes to the matcher after review</span>
      </div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(190px,1fr))] justify-between items-end gap-3.5 p-4.5">
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">University name</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="University of Example"
            aria-invalid={!!fieldErrors.university_name}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.university_name && (
            <span className="text-xs text-status-red">{fieldErrors.university_name}</span>
          )}
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">Record id (optional)</span>
          <input
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="uni-example"
            aria-invalid={!!fieldErrors.master_university_id}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 font-mono text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.master_university_id && (
            <span className="text-xs text-status-red">{fieldErrors.master_university_id}</span>
          )}
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">Country (optional)</span>
          <input
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            placeholder="United Kingdom"
            aria-invalid={!!fieldErrors.country}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.country && (
            <span className="text-xs text-status-red">{fieldErrors.country}</span>
          )}
        </label>
        <div className="flex gap-2.25 justify-evenly">
          <button
            type="submit"
            disabled={creating}
            className="inline-flex h-9.5 items-center justify-center whitespace-nowrap rounded-md border border-transparent bg-primary px-4 font-sans text-[15px] font-medium text-white outline-none transition hover:-translate-y-px hover:bg-primary-hover hover:shadow-[0_4px_14px_rgba(23,53,110,0.30)] disabled:opacity-45 focus-visible:shadow-(--shadow-focus-ring)"
          >
            {creating ? "Adding…" : "Add record"}
          </button>
          <button
            type="button"
            onClick={onCancel}
            className="inline-flex h-9.5 items-center justify-center whitespace-nowrap rounded-md border border-transparent bg-transparent px-4 font-sans text-[15px] font-medium text-ink-muted outline-none transition hover:-translate-y-px hover:bg-hover-subtle hover:text-ink-black focus-visible:shadow-(--shadow-focus-ring)"
          >
            Cancel
          </button>
        </div>
      </div>
    </form>
  );
}
