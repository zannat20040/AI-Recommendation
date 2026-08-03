"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { z } from "zod";
import { api, type PurgeReport, type UniversitySummary } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { validateCountry } from "@/lib/countries";
import { CUTOVER_MAX_POLL_ATTEMPTS, SCRAPE_MAX_POLL_ATTEMPTS, pollTaskUntilTerminal } from "@/lib/pollTask";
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
} from "@/components/icons";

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

// Every real count, at full granularity -- no bar, no collapsing flagged+
// superseded or orphaned+purge_failed into one bucket. Each row only shows
// the fields that are actually non-zero. Colors reuse existing tokens only
// (no new hex values): the 4 established health-pipeline hues for the 6
// chunk states -- health-amber (bright, "needs attention now") for flagged
// vs. the older, more muted status-amber for superseded (already retired,
// less urgent); status-red vs. its lighter status-red-tint the same way for
// orphaned vs. purge-retry. Sources/pdf aren't pipeline-health signals at
// all (just scope metadata), so they stay neutral (ink/ink-muted) rather
// than being forced into the red/amber/cyan/indigo status vocabulary.
function chunkCountItems(u: UniversitySummary) {
  return [
    { count: u.chunks.scraped, label: "Live", colorClass: "text-primary" },
    { count: u.chunks.staging, label: "Staging (awaiting cutover)", colorClass: "text-brand" },
    { count: u.chunks.flagged, label: "Flagged (awaiting purge)", colorClass: "text-health-amber" },
    { count: u.chunks.superseded, label: "Superseded (awaiting purge)", colorClass: "text-status-amber" },
    { count: u.chunks.orphaned, label: "Orphaned (no vector)", colorClass: "text-status-red" },
    { count: u.chunks.purge_failed, label: "Purge retry pending", colorClass: "text-status-red-tint" },
    { count: u.active_urls, label: "sources", colorClass: "text-ink" },
    { count: u.active_pdfs, label: "pdf", colorClass: "text-ink-muted" },
  ].filter((item) => item.count > 0);
}

function ContentSummary({ university: u }: { university: UniversitySummary }) {
  const items = chunkCountItems(u);
  if (items.length === 0) {
    return (
      <span className="flex items-center gap-1.5 text-xs font-semibold text-status-red">
        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-status-red" />
        No content yet
      </span>
    );
  }
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[11px]">
      {items.map((item, i) => (
        <span key={item.label} className="flex items-center gap-2">
          {i > 0 && (
            <span className="text-ink-muted/40" aria-hidden="true">
              ·
            </span>
          )}
          <span className={item.colorClass}>
            {item.count} {item.label}
          </span>
        </span>
      ))}
    </p>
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
  const [addOpen, setAddOpen] = useState(false);
  // Aborts any in-flight poll loop if this page unmounts (e.g. navigating
  // away mid-poll) so it never calls setState on a dead component.
  const abortRef = useRef<AbortController>(new AbortController());
  useEffect(() => {
    const controller = abortRef.current;
    return () => controller.abort();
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
    return universities.filter((u) => {
      const matchesSearch =
        query === "" ||
        u.university_name.toLowerCase().includes(query) ||
        u.master_university_id.toLowerCase().includes(query);
      const matchesCountry =
        countryFilter === "" || (u.country?.toLowerCase() ?? "") === countryFilter;
      return matchesSearch && matchesCountry;
    });
  }, [universities, search, countryFilter]);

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
      setBanner({
        type: "error",
        message: `We couldn't ${actionLabel.toLowerCase()}. Please try again in a moment.`,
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
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-5">
        <div>
          <div
            className="mb-2.5 text-[11px] font-bold uppercase tracking-[2px] text-brand"
            style={{ fontFamily: "var(--font-mono)" }}
          >
            Recommendation Engine
          </div>
          <h1
            className="text-4xl font-extrabold tracking-tight text-white"
            style={{ fontFamily: "var(--font-outfit), sans-serif" }}
          >
            Universities
          </h1>
          <p className="mt-2.5 max-w-md text-sm font-medium text-ink-muted">
            Manage the university data students are matched against.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setAddOpen((v) => !v)}
          aria-expanded={addOpen}
          className="flex shrink-0 items-center gap-2.5 rounded-2xl bg-primary px-6 py-4 text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
        >
          <span className="flex h-5 w-5 items-center justify-center rounded-md bg-white/20">
            <IconPlus className="h-3 w-3" />
          </span>
          Add a university
        </button>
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
        />
      )}

      <div className="flex flex-wrap items-center gap-3">
        <label className="relative min-w-60 flex-1">
          <IconSearch className="pointer-events-none absolute left-4 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by name or id…"
            aria-label="Search universities"
            className="w-full rounded-2xl border border-line bg-surface py-3.5 pl-11 pr-4 text-sm font-medium text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <select
          value={countryFilter}
          onChange={(e) => setCountryFilter(e.target.value)}
          aria-label="Filter by country"
          className="rounded-2xl border border-line bg-surface px-4 py-3.5 text-sm font-semibold text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          <option value="">All countries</option>
          {countryOptions.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
      </div>

      {universities === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : universities.length === 0 ? (
        <EmptyState
          icon={<IconPlus className="h-7 w-7" />}
          message="No universities yet (deploy testing...). Add your first one to start matching students against it."
          actionLabel="Add a university"
          onAction={() => setAddOpen(true)}
        />
      ) : filteredUniversities && filteredUniversities.length === 0 ? (
        <EmptyState
          icon={<IconSearch className="h-7 w-7" />}
          message="No universities match your search."
          actionLabel="Clear filters"
          onAction={() => {
            setSearch("");
            setCountryFilter("");
          }}
        />
      ) : (
        <ul className="flex flex-col gap-3.5">
          {(filteredUniversities ?? []).map((u, index) => (
            <UniversityRow
              key={u.master_university_id}
              university={u}
              index={index}
              busy={busy === u.master_university_id}
              busyAction={busy === u.master_university_id ? busyAction : null}
              onRefreshData={() =>
                runTask(
                  u.master_university_id,
                  "Refresh data",
                  "scrape",
                  () => api.scrape(u.master_university_id),
                  SCRAPE_MAX_POLL_ATTEMPTS,
                  formatScrapeResult,
                )
              }
              onPublishUpdates={() =>
                runTask(
                  u.master_university_id,
                  "Publish updates",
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

// Purely decorative row-position marker (matches the design reference's
// monoBg/monoColor alternation) -- not tied to any real field, just the
// row's position in the current filtered list, so it doesn't claim to mean
// anything beyond "this is the Nth row right now."
const INDEX_COLOR_PAIRS = ["bg-primary/15 text-primary-tint", "bg-brand/15 text-brand-tint"] as const;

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

  return (
    <li className="flex flex-wrap items-center gap-5 rounded-2xl bg-surface px-6 py-5">
      <span
        aria-hidden="true"
        className={`flex h-10.5 w-10.5 shrink-0 items-center justify-center rounded-xl font-mono text-sm font-bold ${INDEX_COLOR_PAIRS[index % 2]}`}
      >
        {String(index + 1).padStart(2, "0")}
      </span>
      <div className="min-w-55 flex-1">
        <Link
          href={`/universities/${u.master_university_id}`}
          className="font-semibold text-ink outline-none hover:text-primary focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          {u.university_name}
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-ink-muted">
          <span>{u.country ?? "Country not set"}</span>
          <span aria-hidden="true" className="opacity-30">
            /
          </span>
          <span className="font-mono text-ink-muted/80">{u.master_university_id}</span>
        </div>
      </div>

      <div className="min-w-60 flex-1 flex flex-col gap-1.5">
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
          label="Refresh data"
          loadingLabel="Refreshing…"
          icon={<IconRefresh />}
          disabled={busy}
          loading={busyAction === "scrape"}
          onClick={onRefreshData}
          severity="info"
        />
        <IconActionButton
          label="Publish updates"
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
          severity="caution"
        />
        <SquareIconButton label="Delete" icon={<IconTrash />} disabled={busy} onClick={onDelete} />
      </div>
    </li>
  );
}

// Four distinct treatments, matching the design reference exactly -- these
// are not interchangeable severities, they read as four different kinds of
// action: "info" (Refresh) is a routine, reversible background job; "primary"
// (Publish) is the main affirmative action on the row so it's the one solid
// fill; "caution" (Clean up) reuses --color-health-amber, NOT the older
// --color-status-amber -- that one is muted/light-mode-oriented (built for
// /alumni's badges) and its hover-bg would flash pale cream against this
// page's dark cards. "destructive" (Delete) has no text treatment here
// because it renders as an icon-only square via SquareIconButton below.
const ACTION_BUTTON_CLASSES = {
  info: "border-brand/35 text-brand hover:bg-brand/10 focus-visible:ring-brand",
  primary: "border-primary bg-primary text-white hover:bg-primary/90 focus-visible:ring-primary",
  caution:
    "border-health-amber/40 text-health-amber hover:bg-health-amber/10 focus-visible:ring-health-amber",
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
      className={`flex items-center gap-1.5 rounded-xl border px-3.5 py-2.5 text-xs font-semibold outline-none disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${ACTION_BUTTON_CLASSES[severity]}`}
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
      className="flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-xl border border-status-red/35 text-status-red outline-none hover:bg-status-red/10 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-status-red focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
    >
      {icon}
    </button>
  );
}

function CreateUniversityCard({
  onCreated,
  onError,
}: {
  onCreated: (name: string, id: string) => Promise<void>;
  onError: (detail: string) => void;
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
    <form onSubmit={submit} className="overflow-hidden rounded-2xl bg-surface" noValidate>
      <div className="flex items-center gap-2.5 bg-primary/10 px-6.5 py-4">
        <span className="h-1.5 w-1.5 rounded-sm bg-primary" />
        <span
          className="text-[11px] font-bold uppercase tracking-wide text-primary-tint"
          style={{ fontFamily: "var(--font-mono)" }}
        >
          New record
        </span>
      </div>
      <div className="grid gap-4 p-6.5 sm:grid-cols-[1.4fr_1fr_1fr_auto] sm:items-end">
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            University name
          </span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="University of Example"
            aria-invalid={!!fieldErrors.university_name}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.university_name && (
            <span className="text-xs text-status-red">{fieldErrors.university_name}</span>
          )}
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Id (optional)
          </span>
          <input
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="uni-example"
            aria-invalid={!!fieldErrors.master_university_id}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 font-mono text-xs text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.master_university_id && (
            <span className="text-xs text-status-red">{fieldErrors.master_university_id}</span>
          )}
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Country (optional)
          </span>
          <input
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            placeholder="United Kingdom"
            aria-invalid={!!fieldErrors.country}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.country && (
            <span className="text-xs text-status-red">{fieldErrors.country}</span>
          )}
        </label>
        <button
          type="submit"
          disabled={creating}
          className="h-12 rounded-xl bg-brand px-7 text-sm font-bold text-paper outline-none hover:bg-brand/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {creating ? "Adding…" : "Add"}
        </button>
      </div>
    </form>
  );
}
