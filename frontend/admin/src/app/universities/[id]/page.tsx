"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  api,
  type DiscoveredLink,
  type PdfRow,
  type PendingDeltaField,
  type SectionCandidate,
  type StaleWhitelistedLink,
  type UniversityDetail,
  type UniversityMetadata,
  type WhitelistUrlRow,
} from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import {
  CUTOVER_MAX_POLL_ATTEMPTS,
  SCRAPE_MAX_POLL_ATTEMPTS,
  formatElapsed,
  pollTaskUntilTerminal,
} from "@/lib/pollTask";
import { formatCutoverResult, formatScrapeResult, type ResultTier } from "@/lib/taskReports";
import {
  IconAlert,
  IconArrowLeft,
  IconCheck,
  IconCleanUp,
  IconEdit,
  IconPublish,
  IconRefresh,
  IconTrash,
  IconUpload,
  IconX,
} from "@/components/icons";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

// Same "info/primary/caution/destructive" vocabulary as the "/" list page's
// row actions, sized up for this page's page-level header buttons -- kept as
// a local copy rather than a shared import so the already-shipped list page
// isn't touched by this page's redesign.
const ACTION_BUTTON_CLASSES = {
  info: "border-brand/35 text-brand hover:bg-brand/10 focus-visible:ring-brand",
  primary: "border-primary bg-primary text-white hover:bg-primary/90 focus-visible:ring-primary",
  caution:
    "border-health-amber/40 text-health-amber hover:bg-health-amber/10 focus-visible:ring-health-amber",
  destructive:
    "border-status-red/40 text-status-red hover:bg-status-red/10 focus-visible:ring-status-red",
} as const;

function ActionButton({
  label,
  loadingLabel,
  icon,
  onClick,
  disabled,
  loading,
  severity,
}: {
  label: string;
  loadingLabel?: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  loading?: boolean;
  severity: keyof typeof ACTION_BUTTON_CLASSES;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`flex items-center gap-2 whitespace-nowrap rounded-xl border px-4 py-2.5 text-[13px] font-bold outline-none disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-paper ${ACTION_BUTTON_CLASSES[severity]}`}
    >
      {loading ? (
        <span
          aria-hidden="true"
          className="h-4 w-4 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current"
        />
      ) : (
        icon
      )}
      {loading ? (loadingLabel ?? label) : label}
    </button>
  );
}

// Smaller, in-card buttons (Save/Cancel/Keep current/Accept/Edit/Remove/
// Restore) -- distinct scale and palette from the page-level ActionButton
// above, matching the reference's row-level button treatment exactly.
const SMALL_BUTTON_CLASSES = {
  primary: "border-primary bg-primary text-white hover:bg-primary/90 focus-visible:ring-primary",
  ghost: "border-line text-ink-muted hover:bg-surface-subtle focus-visible:ring-primary",
  accept: "border-brand bg-brand text-paper hover:bg-brand/90 focus-visible:ring-brand",
  edit: "border-primary/40 text-primary-tint hover:bg-primary/10 focus-visible:ring-primary",
  destructive:
    "border-status-red/35 text-status-red hover:bg-status-red/10 focus-visible:ring-status-red",
} as const;

function SmallButton({
  label,
  icon,
  onClick,
  disabled,
  severity,
}: {
  label: string;
  icon?: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  severity: keyof typeof SMALL_BUTTON_CLASSES;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`flex items-center gap-1 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-bold outline-none disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-offset-surface ${SMALL_BUTTON_CLASSES[severity]}`}
    >
      {icon}
      {label}
    </button>
  );
}


function StatusPill({ status }: { status: string }) {
  const active = status === "active";
  const label = active ? "Active" : status.charAt(0).toUpperCase() + status.slice(1);
  return (
    <span
      className={`inline-flex w-fit items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[11px] font-bold ${
        active ? "border-brand/30 bg-brand/12 text-brand" : "border-status-red/30 bg-status-red/12 text-status-red"
      }`}
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${active ? "bg-brand" : "bg-status-red"}`} />
      {label}
    </span>
  );
}

function Tag({ tone = "amber", children }: { tone?: "amber" | "brand"; children: React.ReactNode }) {
  const cls =
    tone === "brand" ? "border-brand/30 bg-brand/12 text-brand" : "border-health-amber/30 bg-health-amber/12 text-health-amber";
  return (
    <span className={`w-fit whitespace-nowrap rounded-full border px-2 py-0.5 text-[10.5px] font-bold ${cls}`}>
      {children}
    </span>
  );
}

function CardHeader({
  title,
  subtitle,
  right,
}: {
  title: string;
  subtitle: string;
  right?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-2.5 border-b border-line/60 px-6.5 py-5">
      <div>
        <div className="text-[16.5px] font-bold text-ink" style={OUTFIT}>
          {title}
        </div>
        <p className="mt-1 max-w-lg text-xs font-medium text-ink-muted">{subtitle}</p>
      </div>
      {right}
    </div>
  );
}

function LoadingState() {
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-4 rounded-2xl bg-surface px-6 py-24 text-center"
    >
      <span
        aria-hidden="true"
        className="h-9 w-9 animate-spin rounded-full border-[3px] border-line border-t-primary"
      />
      <p className="text-sm font-medium text-ink-muted">Loading university details…</p>
    </div>
  );
}

export default function UniversityDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const [detail, setDetail] = useState<UniversityDetail | null>(null);
  // Distinct from `detail === null` -- that's also true after a load
  // FAILURE, and we don't want "Loading…" to hang around forever once we
  // already know it's never going to arrive (see the error banner instead).
  const [loading, setLoading] = useState(true);
  // "banner" not "toast" -- named for consistency with the "/" list page;
  // destructive-action confirmations go through the shared confirmAction
  // helper (which owns its own Sonner toast internally), not this state.
  const [banner, setBanner] = useState<
    { type: ResultTier; title: string; detail?: string } | null
  >(null);
  const [busy, setBusy] = useState(false);
  // Which async (polled) action busy is running -- lets the specific clicked
  // button show a spinner instead of every button just going flatly
  // disabled. Clean up/Delete are synchronous and don't use this.
  const [busyAction, setBusyAction] = useState<"scrape" | "cutover" | null>(null);
  const [gone, setGone] = useState(false);
  // per-source scrape selection: whitelist url ids + pdf section ids
  const [selectedUrlIds, setSelectedUrlIds] = useState<Set<number>>(new Set());
  const [selectedSectionIds, setSelectedSectionIds] = useState<Set<number>>(new Set());
  const selectedCount = selectedUrlIds.size + selectedSectionIds.size;
  // Aborts any in-flight poll loop if this page unmounts (e.g. navigating
  // away mid-poll) so it never calls setState on a dead component.
  const abortRef = useRef<AbortController>(new AbortController());
  useEffect(() => {
    const controller = abortRef.current;
    return () => controller.abort();
  }, []);

  function toggleIn(set: Set<number>, id: number): Set<number> {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  }

  const refresh = useCallback(async () => {
    try {
      setDetail(await api.getUniversity(id));
    } catch (exc) {
      setBanner({
        type: "error",
        title: "Couldn't load this university",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function run(
    label: string,
    action: () => Promise<unknown>,
    options?: { removesEntity?: boolean },
  ) {
    setBusy(true);
    setBanner(null);
    try {
      const result = await action();
      setBanner({ type: "success", title: label, detail: summarize(result) });
      if (options?.removesEntity) {
        setGone(true);
      } else {
        await refresh();
      }
    } catch (exc) {
      console.error(`${label} failed:`, exc);
      setBanner({
        type: "error",
        title: `${label} failed`,
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      setBusy(false);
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
    label: string,
    actionKind: "scrape" | "cutover",
    enqueue: () => Promise<{ task_id: string }>,
    maxAttempts: number,
    format: (result: unknown) => { tier: ResultTier; message: string },
  ) {
    setBusy(true);
    setBusyAction(actionKind);
    setBanner(null);
    try {
      const { task_id } = await enqueue();
      const outcome = await pollTaskUntilTerminal(task_id, maxAttempts, abortRef.current.signal);
      if (outcome.kind === "aborted") return; // page unmounted mid-poll -- nothing left to update
      if (outcome.kind === "success") {
        const { tier, message } = format(outcome.result);
        setBanner({ type: tier, title: label, detail: message });
      } else if (outcome.kind === "failure") {
        setBanner({ type: "error", title: `${label} failed`, detail: outcome.error });
      } else {
        setBanner({
          type: "pending",
          title: label,
          detail: "This is taking longer than expected — it may still finish in the background.",
        });
      }
      await refresh();
    } catch (exc) {
      // Real UX fix (2026-08-05) -- mirrors page.tsx's runTask: a lock
      // conflict (409, a scrape/cutover for this university already running)
      // now carries the real in-flight task_id + how long it's been going,
      // so this watches THAT task to real completion instead of leaving the
      // user at an opaque "failed" banner with no path to resolution.
      if (exc instanceof ApiError && exc.taskId) {
        const startedText =
          exc.elapsedSeconds != null ? ` (started ${formatElapsed(exc.elapsedSeconds)})` : "";
        setBanner({
          type: "pending",
          title: label,
          detail: `A ${actionKind} for this university is already running${startedText}. Watching it for you…`,
        });
        try {
          const outcome = await pollTaskUntilTerminal(exc.taskId, maxAttempts, abortRef.current.signal);
          if (outcome.kind === "aborted") return;
          if (outcome.kind === "success") {
            const { tier, message } = format(outcome.result);
            setBanner({ type: tier, title: label, detail: message });
          } else if (outcome.kind === "failure") {
            setBanner({ type: "error", title: `${label} failed`, detail: outcome.error });
          } else {
            setBanner({
              type: "pending",
              title: label,
              detail: `The in-flight ${actionKind} is taking longer than expected — it may still finish in the background.`,
            });
          }
          await refresh();
        } catch (pollExc) {
          console.error(`watching in-flight ${actionKind} failed:`, pollExc);
        }
        return;
      }
      console.error(`${label} failed:`, exc);
      setBanner({
        type: "error",
        title: `${label} failed`,
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      setBusy(false);
      setBusyAction(null);
    }
  }

  if (gone) {
    return (
      <div className="flex flex-col items-center gap-4 rounded-2xl bg-surface px-6 py-16 text-center">
        <span className="flex h-14 w-14 items-center justify-center rounded-full bg-brand/15 text-brand">
          <IconCheck className="h-6 w-6" />
        </span>
        <p className="max-w-sm text-sm font-medium text-ink-muted">
          {banner?.title ?? "This university was deleted."}
        </p>
        <Link
          href="/"
          className="flex items-center gap-1.5 rounded-2xl bg-primary px-5 py-3 text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
        >
          Back to universities
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <Link
        href="/"
        className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink-muted outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
      >
        <IconArrowLeft className="h-3.5 w-3.5" />
        Back to universities
      </Link>

      {detail && (
        <div className="flex flex-wrap items-start justify-between gap-5">
          <div>
            <h1 className="text-[30px] font-extrabold tracking-tight text-ink" style={OUTFIT}>
              {detail.metadata.university_name}
            </h1>
            <div className="mt-1.5 font-mono text-xs text-ink-muted/70">{id}</div>
            {detail.metadata.country && (
              <div className="mt-1 text-xs font-medium text-ink-muted">{detail.metadata.country}</div>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            {selectedCount > 0 && (
              <ActionButton
                label={`Refresh selected (${selectedCount})`}
                loadingLabel="Refreshing…"
                icon={<IconRefresh className="h-4 w-4" />}
                severity="info"
                disabled={busy}
                loading={busyAction === "scrape"}
                onClick={() =>
                  runTask(
                    "Refresh selected",
                    "scrape",
                    async () => {
                      const result = await api.scrape(id, {
                        url_ids: [...selectedUrlIds],
                        section_ids: [...selectedSectionIds],
                      });
                      setSelectedUrlIds(new Set());
                      setSelectedSectionIds(new Set());
                      return result;
                    },
                    SCRAPE_MAX_POLL_ATTEMPTS,
                    formatScrapeResult,
                  )
                }
              />
            )}
            <ActionButton
              label="Refresh data"
              loadingLabel="Refreshing…"
              icon={<IconRefresh className="h-4 w-4" />}
              severity="info"
              disabled={busy}
              loading={busyAction === "scrape"}
              onClick={() => runTask("Refresh data", "scrape", () => api.scrape(id), SCRAPE_MAX_POLL_ATTEMPTS, formatScrapeResult)}
            />
            <ActionButton
              label="Publish updates"
              loadingLabel="Publishing…"
              icon={<IconPublish className="h-4 w-4" />}
              severity="primary"
              disabled={busy}
              loading={busyAction === "cutover"}
              onClick={() =>
                runTask("Publish updates", "cutover", () => api.cutover(id), CUTOVER_MAX_POLL_ATTEMPTS, formatCutoverResult)
              }
            />
            {detail.metadata.data_source === "excel_import" && detail.excel_chunks_live > 0 && (
              <ActionButton
                label="Remove Excel data"
                icon={<IconCleanUp className="h-4 w-4" />}
                severity="caution"
                disabled={busy}
                onClick={() =>
                  confirmAction({
                    description: `Remove the imported Excel data for ${detail.metadata.university_name}? Its excel-sourced content will be flagged for removal (permanently deleted on the next Clean up) — real scraped content added since then is not affected.`,
                    confirmLabel: "Remove Excel data",
                    onConfirm: () => run("Remove Excel data", () => api.removeExcelData(id)),
                  })
                }
              />
            )}
            <ActionButton
              label="Clean up"
              icon={<IconCleanUp className="h-4 w-4" />}
              severity="caution"
              disabled={busy}
              onClick={() =>
                confirmAction({
                  description: `Clean up old content for ${detail.metadata.university_name}? Content that's already been replaced or removed will be permanently deleted. This can't be undone.`,
                  confirmLabel: "Clean up",
                  onConfirm: () => run("Clean up", () => api.purge(id)),
                })
              }
            />
            <ActionButton
              label="Delete"
              icon={<IconTrash className="h-4 w-4" />}
              severity="destructive"
              disabled={busy}
              onClick={() =>
                confirmAction({
                  description: `Permanently delete ${detail.metadata.university_name} and everything stored for it? This can't be undone.`,
                  confirmLabel: "Delete",
                  onConfirm: () => run("Delete", () => api.deleteUniversity(id), { removesEntity: true }),
                })
              }
            />
          </div>
        </div>
      )}

      {banner && (
        <div
          className={`flex items-start gap-3 rounded-2xl border px-4.5 py-3.5 ${
            banner.type === "success"
              ? "border-brand/30 bg-brand/10"
              : banner.type === "pending"
                ? "border-health-amber/30 bg-health-amber/10"
                : "border-status-red/30 bg-status-red/10"
          }`}
        >
          <span
            className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${
              banner.type === "success"
                ? "bg-brand/25 text-brand-tint"
                : banner.type === "pending"
                  ? "bg-health-amber/25 text-health-amber"
                  : "bg-status-red/25 text-status-red-tint"
            }`}
          >
            {banner.type === "success" ? (
              <IconCheck className="h-3.5 w-3.5" />
            ) : (
              <IconX className="h-3.5 w-3.5" />
            )}
          </span>
          <div
            className={`flex-1 ${
              banner.type === "success"
                ? "text-brand-tint"
                : banner.type === "pending"
                  ? "text-health-amber"
                  : "text-status-red-tint"
            }`}
          >
            <p className="text-sm font-bold">{banner.title}</p>
            {banner.detail && <p className="mt-0.5 text-[13px] font-medium opacity-85">{banner.detail}</p>}
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            aria-label="Dismiss"
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg opacity-60 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-current"
          >
            <IconX className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {loading ? (
        <LoadingState />
      ) : detail === null ? null : (
        <>
          <RequirementsCard id={id} metadata={detail.metadata} busy={busy} run={run} />
          <ChunksCard detail={detail} />
          <DeltaCard
            id={id}
            fields={detail.pending_delta_fields}
            latestError={detail.latest_delta_check_error}
            busy={busy}
            run={run}
          />
          <LinksCard
            id={id}
            whitelist={detail.whitelist}
            busy={busy}
            run={run}
            selected={selectedUrlIds}
            onToggle={(urlId) => setSelectedUrlIds((prev) => toggleIn(prev, urlId))}
          />
          <PdfsCard
            id={id}
            pdfs={detail.pdfs}
            busy={busy}
            run={run}
            selected={selectedSectionIds}
            onToggle={(sectionId) => setSelectedSectionIds((prev) => toggleIn(prev, sectionId))}
          />
        </>
      )}
    </div>
  );
}

type RunFn = (
  label: string,
  action: () => Promise<unknown>,
  options?: { removesEntity?: boolean },
) => Promise<void>;

function summarize(result: unknown): string {
  if (result !== null && typeof result === "object") {
    const r = result as Record<string, unknown>;
    if ("task_id" in r) return `task ${String(r.task_id)}`;
    if ("success" in r) {
      const counts = Object.entries(r)
        .filter(([k, v]) => typeof v === "number" && v !== 0 && k !== "id")
        .map(([k, v]) => `${k.replaceAll("_", " ")}: ${String(v)}`)
        .join(", ");
      return r.success === true ? `done (${counts || "nothing to do"})` : `FAILED: ${String(r.error ?? "")}`;
    }
  }
  return "done";
}

const NUMERIC_REQUIREMENT_FIELDS = [
  { key: "min_ielts_required", label: "Min IELTS", step: 0.5, min: 0, max: 9 },
  { key: "min_pte_required", label: "Min PTE", step: 1, min: 10, max: 90 },
  {
    key: "min_ielts_equivalent_required",
    label: "Min IELTS-equivalent (internal test)",
    step: 1,
    min: 0,
    max: 9,
  },
  { key: "min_cgpa_required", label: "Min CGPA", step: 0.01, min: 0.01, max: 100 },
  { key: "max_study_gap_years", label: "Max study gap (years)", step: 1, min: 0, max: 20 },
  {
    key: "average_tuition_fee_annual_gbp",
    label: "Avg tuition fee (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
  {
    key: "average_living_cost_annual_gbp",
    label: "Avg living cost (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
] as const;

const TRI_STATE_REQUIREMENT_FIELDS = [
  { key: "moi_allowed", label: "MOI letter accepted" },
  { key: "ielts_equivalent_allowed", label: "IELTS-equivalent tests accepted" },
  { key: "scholarship_available", label: "Scholarship available" },
] as const;

const ARRAY_REQUIREMENT_FIELDS = [
  { key: "available_intakes", label: "Available intakes" },
  { key: "available_degrees", label: "Available degrees" },
] as const;

const TEXT_REQUIREMENT_FIELDS = [{ key: "apply_url", label: "Apply URL" }] as const;

function triStateToInput(value: boolean | null): string {
  if (value === true) return "true";
  if (value === false) return "false";
  return "";
}

function fieldInputClasses(verified: boolean): string {
  const borderClass = verified ? "border-brand/35" : "border-health-amber/30";
  return `w-full box-border rounded-xl border ${borderClass} bg-paper px-3.5 py-3 text-[13.5px] text-ink outline-none placeholder:text-ink-muted/45 focus-visible:border-primary`;
}

function FieldStatus({ verified }: { verified: boolean }) {
  return (
    <div
      className={`mt-1.5 flex items-center gap-1.5 text-[11px] font-semibold ${
        verified ? "text-brand" : "text-health-amber"
      }`}
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${verified ? "bg-brand" : "bg-health-amber"}`} />
      {verified ? "Confirmed" : "Not yet verified"}
    </div>
  );
}

function RequirementsCard({
  id,
  metadata,
  busy,
  run,
}: {
  id: string;
  metadata: UniversityMetadata;
  busy: boolean;
  run: RunFn;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [metadataKey, setMetadataKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Reset from the server's current values whenever they actually change (a
  // successful save bumps last_updated) — not on every render, so in-progress
  // edits aren't clobbered, matching DeltaCard's deltaKey pattern.
  useEffect(() => {
    if (metadata.last_updated !== metadataKey) {
      setMetadataKey(metadata.last_updated);
      setValues({
        min_ielts_required: metadata.min_ielts_required?.toString() ?? "",
        min_pte_required: metadata.min_pte_required?.toString() ?? "",
        min_ielts_equivalent_required: metadata.min_ielts_equivalent_required?.toString() ?? "",
        min_cgpa_required: metadata.min_cgpa_required?.toString() ?? "",
        max_study_gap_years: metadata.max_study_gap_years?.toString() ?? "",
        moi_allowed: triStateToInput(metadata.moi_allowed),
        ielts_equivalent_allowed: triStateToInput(metadata.ielts_equivalent_allowed),
        scholarship_available: triStateToInput(metadata.scholarship_available),
        average_tuition_fee_annual_gbp: metadata.average_tuition_fee_annual_gbp?.toString() ?? "",
        average_living_cost_annual_gbp: metadata.average_living_cost_annual_gbp?.toString() ?? "",
        available_intakes: metadata.available_intakes?.join(", ") ?? "",
        available_degrees: metadata.available_degrees?.join(", ") ?? "",
        apply_url: metadata.apply_url ?? "",
      });
      setTouched(new Set());
      setFormError(null);
    }
  }, [metadata, metadataKey]);

  function markTouched(key: string, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
    setTouched((prev) => new Set(prev).add(key));
  }

  function buildPatch(): Record<string, number | boolean | string[] | string | null> | null {
    const patch: Record<string, number | boolean | string[] | string | null> = {};
    for (const field of NUMERIC_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      if (raw === "") {
        patch[field.key] = null;
        continue;
      }
      const parsed = Number(raw);
      if (Number.isNaN(parsed)) {
        setFormError(`${field.label} must be a number, or blank to clear it.`);
        return null;
      }
      patch[field.key] = parsed;
    }
    for (const field of TRI_STATE_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key];
      patch[field.key] = raw === "" ? null : raw === "true";
    }
    for (const field of ARRAY_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      patch[field.key] =
        raw === ""
          ? null
          : raw
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
    }
    for (const field of TEXT_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      patch[field.key] = raw === "" ? null : raw;
    }
    return patch;
  }

  const allFieldKeys = [
    ...NUMERIC_REQUIREMENT_FIELDS.map((f) => f.key),
    ...TRI_STATE_REQUIREMENT_FIELDS.map((f) => f.key),
    ...ARRAY_REQUIREMENT_FIELDS.map((f) => f.key),
    ...TEXT_REQUIREMENT_FIELDS.map((f) => f.key),
  ];
  const unverifiedCount = allFieldKeys.filter((key) => metadata[key] === null).length;

  return (
    <section className="rounded-2xl bg-surface overflow-hidden">
      <CardHeader
        title="Admission requirements & costs"
        subtitle="What students need to qualify, and what it costs — shown to students once confirmed."
        right={
          unverifiedCount > 0 && (
            <span className="flex items-center gap-1.5 whitespace-nowrap text-xs font-bold text-health-amber">
              <span className="h-1.5 w-1.5 rounded-full bg-health-amber" />
              {unverifiedCount} field{unverifiedCount === 1 ? "" : "s"} need your review
            </span>
          )
        }
      />

      <div className="grid gap-4.5 px-6.5 py-6 grid-cols-[repeat(auto-fit,minmax(210px,1fr))]">
        {NUMERIC_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          return (
            <label key={field.key} className="flex flex-col">
              <span className="mb-2 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <input
                type="number"
                step={field.step}
                min={field.min}
                max={field.max}
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified"
                className={fieldInputClasses(verified)}
              />
              {!touched.has(field.key) && <FieldStatus verified={verified} />}
            </label>
          );
        })}
        {TRI_STATE_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          return (
            <label key={field.key} className="flex flex-col">
              <span className="mb-2 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <select
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                className={fieldInputClasses(verified)}
              >
                <option value="">Not yet verified</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
              {!touched.has(field.key) && <FieldStatus verified={verified} />}
            </label>
          );
        })}
        {ARRAY_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          return (
            <label key={field.key} className="flex flex-col">
              <span className="mb-2 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <input
                type="text"
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified (comma-separated)"
                className={fieldInputClasses(verified)}
              />
              {!touched.has(field.key) && <FieldStatus verified={verified} />}
            </label>
          );
        })}
        {TEXT_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          return (
            <label key={field.key} className="flex flex-col">
              <span className="mb-2 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <input
                type="text"
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="https://university.edu/apply"
                className={fieldInputClasses(verified)}
              />
              {!touched.has(field.key) && <FieldStatus verified={verified} />}
            </label>
          );
        })}
      </div>

      {formError && <p className="px-6.5 text-sm text-status-red-tint">{formError}</p>}

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line/60 px-6.5 py-5">
        <p className="max-w-md text-xs font-medium text-ink-muted">
          Editing here overrides what we pulled automatically. It&apos;s recorded distinctly from
          scrape-confirmed values, but counts as confirmed either way.
        </p>
        <button
          type="button"
          disabled={busy || touched.size === 0}
          onClick={() => {
            setFormError(null);
            const patch = buildPatch();
            if (patch === null) return;
            void run("Save requirements", () => api.updateRequirements(id, patch));
          }}
          className="whitespace-nowrap rounded-xl bg-primary px-5.5 py-3 text-[13px] font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          Save changes{touched.size > 0 ? ` (${touched.size})` : ""}
        </button>
      </div>
    </section>
  );
}

// Real backend state has 6 distinct chunk buckets (not the 4 generic ones
// this design was mocked up with) -- kept all 6, since orphaned vs
// purge_failed and flagged vs superseded each mean different actionable
// things (see docs/gotchas.md §9.2). Color mapping mirrors the "/" list
// page's segmented bar: indigo=scraped, cyan=staging, amber=flagged/
// superseded, red=orphaned/purge_failed.
const CHUNK_TILES: {
  key: keyof UniversityDetail["chunks"];
  label: string;
  dotClass: string;
  textClass: string;
}[] = [
  { key: "scraped", label: "Live", dotClass: "bg-primary", textClass: "text-primary" },
  { key: "staging", label: "Staging (awaiting cutover)", dotClass: "bg-brand", textClass: "text-brand" },
  { key: "flagged", label: "Flagged (awaiting purge)", dotClass: "bg-health-amber", textClass: "text-health-amber" },
  { key: "superseded", label: "Superseded (awaiting purge)", dotClass: "bg-health-amber", textClass: "text-health-amber" },
  { key: "orphaned", label: "Orphaned (no vector)", dotClass: "bg-status-red", textClass: "text-status-red" },
  { key: "purge_failed", label: "Purge retry pending", dotClass: "bg-status-red", textClass: "text-status-red" },
];

function ChunksCard({ detail }: { detail: UniversityDetail }) {
  const c = detail.chunks;
  const total = c.scraped + c.staging + c.flagged + c.superseded + c.orphaned + c.purge_failed;
  return (
    <section className="rounded-2xl bg-surface px-6.5 py-5.5">
      <div className="text-[15.5px] font-bold text-ink" style={OUTFIT}>
        Processed content
      </div>
      <p className="mt-1 text-xs font-medium text-ink-muted">
        The pieces of text we&apos;ve broken this site into for matching, by state.
      </p>
      {total === 0 ? (
        <p className="mt-4.5 text-sm text-ink-muted">No chunks yet — run a scrape.</p>
      ) : (
        <div className="mt-4.5 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
          {CHUNK_TILES.map((tile) => (
            <div key={tile.key} className="rounded-xl border border-line/60 bg-paper px-3.5 py-3">
              <div className={`flex items-center gap-1.5 text-[11px] font-bold ${tile.textClass}`}>
                <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${tile.dotClass}`} />
                <span className="truncate">{tile.label}</span>
              </div>
              <div className="mt-1.5 text-[22px] font-extrabold text-ink" style={OUTFIT}>
                {c[tile.key]}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function DeltaCard({
  id,
  fields,
  latestError,
  busy,
  run,
}: {
  id: string;
  fields: PendingDeltaField[];
  latestError: string | null;
  busy: boolean;
  run: RunFn;
}) {
  // which row (if any) currently has its edit input open, and its draft value
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editValue, setEditValue] = useState("");

  function resolve(fieldId: number, action: "keep" | "accept" | "edit", value?: unknown) {
    void run("Field resolved", () => api.resolveDeltaField(id, fieldId, action, value));
    setEditingId(null);
  }

  if (fields.length === 0 && !latestError) {
    return (
      <section className="rounded-2xl bg-surface overflow-hidden">
        <CardHeader
          title="Fact-check review"
          subtitle="Flags raised when something looks off or out of date — pick which value to keep."
        />
        <p className="px-6.5 py-6 text-sm text-ink-muted">No pending fields.</p>
      </section>
    );
  }

  return (
    <section className="rounded-2xl bg-surface overflow-hidden">
      <CardHeader
        title="Fact-check review"
        subtitle="Flags raised when something looks off or out of date — pick which value to keep."
      />
      {latestError && (
        <div className="mx-6.5 mt-5 flex items-start gap-2.5 rounded-xl border border-status-red/30 bg-status-red/10 px-4 py-3 text-xs font-medium text-status-red-tint">
          <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            We couldn&apos;t check this university for updates last time: {latestError} — re-scrape
            to retry.
          </span>
        </div>
      )}
      {fields.length === 0 ? (
        <p className="px-6.5 py-6 text-sm text-ink-muted">No pending fields.</p>
      ) : (
        <div className="flex flex-col">
          {fields.map((field, i) => {
            const isNew = field.current === null;
            const isEditing = editingId === field.id;
            return (
              <div
                key={field.id}
                className={`flex flex-wrap items-center gap-4 px-6.5 py-4 ${i > 0 ? "border-t border-line/40" : ""}`}
              >
                <div className="flex min-w-37.5 items-center gap-2">
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${isNew ? "bg-brand" : "bg-health-amber"}`} />
                  <span className="font-mono text-xs font-bold text-ink/85">{field.field_name}</span>
                </div>
                <div className="flex flex-1 items-center gap-2.5 text-[13px] text-ink-muted">
                  <span>{field.current === null ? "—" : String(field.current)}</span>
                  <span className="text-ink-muted/40">→</span>
                  {isEditing ? (
                    <input
                      autoFocus
                      value={editValue}
                      aria-label={`edited value for ${field.field_name}`}
                      onChange={(e) => setEditValue(e.target.value)}
                      className="w-32 rounded-lg border border-primary bg-paper px-2.5 py-1 text-[13px] text-ink outline-none"
                    />
                  ) : (
                    <span className="rounded-lg bg-brand/10 px-2.5 py-1 text-[13px] font-bold text-brand">
                      {String(field.proposed)}
                    </span>
                  )}
                </div>
                <div className="ml-auto flex flex-wrap gap-1.5">
                  {isEditing ? (
                    <>
                      <SmallButton
                        label="Save"
                        severity="primary"
                        disabled={busy}
                        onClick={() => resolve(field.id, "edit", editValue)}
                      />
                      <SmallButton label="Cancel" severity="ghost" onClick={() => setEditingId(null)} />
                    </>
                  ) : (
                    <>
                      <SmallButton
                        label="Keep current"
                        severity="ghost"
                        disabled={busy}
                        onClick={() => resolve(field.id, "keep")}
                      />
                      <SmallButton
                        label="Accept"
                        severity="accept"
                        disabled={busy}
                        onClick={() => resolve(field.id, "accept")}
                      />
                      <SmallButton
                        label="Edit"
                        icon={<IconEdit className="h-3 w-3" />}
                        severity="edit"
                        disabled={busy}
                        onClick={() => {
                          setEditValue(String(field.proposed));
                          setEditingId(field.id);
                        }}
                      />
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function LinksCard({
  id,
  whitelist,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  whitelist: WhitelistUrlRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<number>;
  onToggle: (urlId: number) => void;
}) {
  return (
    <section className="rounded-2xl bg-surface overflow-hidden">
      <CardHeader title="Approved web pages" subtitle="Pages we're allowed to read from for this university." />
      {whitelist.length === 0 ? (
        <p className="px-6.5 py-6 text-sm text-ink-muted">No links yet — discover some below.</p>
      ) : (
        <div className="flex flex-col">
          <div className="grid grid-cols-[28px_1fr_110px_100px] gap-3.5 border-b border-line/40 px-6.5 py-3 text-[10.5px] font-bold uppercase tracking-wide text-ink-muted/50">
            <span />
            <span>Page</span>
            <span>Status</span>
            <span className="text-right">Actions</span>
          </div>
          {whitelist.map((row, i) => (
            <div
              key={row.id}
              className={`grid grid-cols-[28px_1fr_110px_100px] items-center gap-3.5 px-6.5 py-4 ${i < whitelist.length - 1 ? "border-b border-line/30" : ""}`}
            >
              <span>
                {row.status === "active" && (
                  <input
                    type="checkbox"
                    aria-label={`select ${row.url} for scrape`}
                    checked={selected.has(row.id)}
                    onChange={() => onToggle(row.id)}
                    className="h-4 w-4 accent-primary"
                  />
                )}
              </span>
              <div className="min-w-0">
                <span className="block truncate font-mono text-xs text-ink/85">{row.url}</span>
                {row.last_scrape_error && (
                  <span className="mt-0.5 block text-[11px] text-status-red-tint">
                    last scrape failed: {row.last_scrape_error}
                  </span>
                )}
              </div>
              <StatusPill status={row.status} />
              <div className="text-right">
                {row.status === "active" ? (
                  <SmallButton
                    label="Remove"
                    severity="destructive"
                    disabled={busy}
                    onClick={() =>
                      confirmAction({
                        description:
                          "Remove this link? Its live chunks are flagged immediately and staged chunks are retired (restorable, not deleted).",
                        confirmLabel: "Remove",
                        onConfirm: () => run("Remove link", () => api.removeUrl(id, row.id)),
                      })
                    }
                  />
                ) : (
                  <SmallButton
                    label="Restore"
                    severity="ghost"
                    disabled={busy}
                    onClick={() => run("Restore link", () => api.restoreUrl(id, row.id))}
                  />
                )}
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="border-t border-line/60 px-6.5 py-6.5">
        <DiscoverPanel id={id} busy={busy} run={run} />
      </div>
    </section>
  );
}

function DiscoverPanel({ id, busy, run }: { id: string; busy: boolean; run: RunFn }) {
  const [siteUrl, setSiteUrl] = useState("");
  const [keywords, setKeywords] = useState("");
  const [candidates, setCandidates] = useState<DiscoveredLink[] | null>(null);
  const [stale, setStale] = useState<StaleWhitelistedLink[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);

  async function discover() {
    setDiscovering(true);
    setDiscoverError(null);
    setCandidates(null);
    setStale([]);
    setSelected(new Set());
    try {
      const result = await api.discoverLinks(id, siteUrl, keywords.trim() || null);
      setCandidates(result.links);
      setStale(result.stale_whitelisted);
    } catch (exc) {
      setDiscoverError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setDiscovering(false);
    }
  }

  function toggle(url: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(url)) next.delete(url);
      else next.add(url);
      return next;
    });
  }

  return (
    <div>
      <div className="text-sm font-bold text-ink" style={OUTFIT}>
        Find more pages
      </div>
      <p className="mb-3.5 mt-1 text-xs font-medium text-ink-muted">
        Give us a starting address and we&apos;ll suggest more pages from the same site.
      </p>
      <div className="flex flex-wrap gap-2.5">
        <input
          value={siteUrl}
          onChange={(e) => setSiteUrl(e.target.value)}
          placeholder="https://university.ac.uk"
          className="min-w-55 flex-1 box-border rounded-xl border border-line bg-paper px-3.5 py-3 text-[13.5px] text-ink outline-none focus-visible:border-primary"
        />
        <input
          value={keywords}
          onChange={(e) => setKeywords(e.target.value)}
          placeholder="keywords, comma-separated (max 5)"
          className="min-w-55 flex-1 box-border rounded-xl border border-line bg-paper px-3.5 py-3 text-[13.5px] text-ink outline-none focus-visible:border-primary"
        />
        <button
          type="button"
          onClick={() => void discover()}
          disabled={discovering || siteUrl.trim() === ""}
          className="whitespace-nowrap rounded-xl bg-brand px-5.5 py-3 text-[13.5px] font-extrabold text-paper outline-none hover:bg-brand/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-brand"
        >
          {discovering ? "Discovering…" : "Discover"}
        </button>
      </div>
      {discoverError && <p className="mt-2.5 text-xs font-medium text-status-red-tint">{discoverError}</p>}
      {stale.length > 0 && (
        <div className="mt-4 rounded-xl border border-status-red/30 bg-status-red/10 p-4">
          <div className="mb-2.5 text-xs font-bold text-status-red-tint">
            Stale whitelisted links — direct probe confirmed they are gone
          </div>
          <ul className="flex flex-col gap-2">
            {stale.map((link) => (
              <li key={link.id} className="flex flex-wrap items-center gap-2.5 text-xs">
                <span className="w-fit whitespace-nowrap rounded-full border border-status-red/30 bg-status-red/12 px-2 py-0.5 font-bold text-status-red">
                  {link.reason}
                </span>
                <span className="break-all font-mono text-[11px] text-ink-muted">{link.url}</span>
                <div className="ml-auto">
                  <SmallButton
                    label="Remove"
                    severity="destructive"
                    disabled={busy}
                    onClick={() =>
                      confirmAction({
                        description:
                          "Remove this stale link? Its live chunks are flagged immediately (restorable, not deleted).",
                        confirmLabel: "Remove",
                        onConfirm: () =>
                          void run("Remove stale link", async () => {
                            const result = await api.removeUrl(id, link.id);
                            setStale((prev) => prev.filter((s) => s.id !== link.id));
                            return result;
                          }),
                      })
                    }
                  />
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
      {candidates && (
        <>
          <ul className="mt-4 max-h-72 space-y-1 overflow-y-auto rounded-xl border border-line/60 p-1">
            {candidates.map((link) => (
              <li
                key={link.normalized_url}
                className="flex flex-wrap items-center gap-2.5 rounded-lg px-3 py-2.5 text-xs hover:bg-ink/3"
              >
                <input
                  type="checkbox"
                  checked={selected.has(link.url)}
                  disabled={link.already_whitelisted}
                  onChange={() => toggle(link.url)}
                  className="h-4 w-4 shrink-0 accent-primary"
                />
                <span className="truncate break-all font-mono text-[11.5px] text-ink/80">{link.url}</span>
                {link.suggested_data_type && <Tag>{link.suggested_data_type}</Tag>}
                {link.already_whitelisted && <Tag tone="brand">whitelisted</Tag>}
              </li>
            ))}
          </ul>
          <button
            type="button"
            disabled={busy || selected.size === 0}
            onClick={() =>
              void run("Add links", async () => {
                const result = await api.addWhitelistUrls(id, [...selected]);
                setCandidates(null);
                setSelected(new Set());
                return result;
              })
            }
            className="mt-3.5 rounded-xl bg-primary px-4.5 py-2.5 text-[13px] font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary"
          >
            Add {selected.size} selected to approved list
          </button>
        </>
      )}
    </div>
  );
}

function SectionReviewPanel({ id, pdfId, busy, run }: { id: string; pdfId: string; busy: boolean; run: RunFn }) {
  const [candidates, setCandidates] = useState<SectionCandidate[] | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  async function review() {
    setLoading(true);
    setReviewError(null);
    setCandidates(null);
    setChosen(new Set());
    try {
      const { sections } = await api.listSections(id, pdfId);
      setCandidates(sections);
    } catch (exc) {
      setReviewError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }

  function toggle(index: number) {
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  return (
    <div className="rounded-xl border border-line/60 bg-paper/60 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => void review()}
          disabled={loading || busy}
          className="whitespace-nowrap rounded-lg bg-health-amber px-4 py-2.5 text-[13px] font-extrabold text-paper outline-none hover:bg-health-amber/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-health-amber"
        >
          {loading ? "Splitting…" : "Review sections"}
        </button>
        <span className="text-[11.5px] font-medium text-ink-muted">
          heading-split candidates — pick the ones worth scraping
        </span>
      </div>
      {reviewError && <p className="mt-2.5 text-xs font-medium text-status-red-tint">{reviewError}</p>}
      {candidates && candidates.length === 0 && (
        <p className="mt-2.5 text-xs text-ink-muted">No sections found in this PDF.</p>
      )}
      {candidates && candidates.length > 0 && (
        <>
          <ul className="mt-3 max-h-72 space-y-1 overflow-y-auto">
            {candidates.map((section) => (
              <li
                key={section.section_index}
                className="flex flex-wrap items-center gap-2.5 rounded-lg px-2 py-2 text-xs hover:bg-ink/3"
              >
                <input
                  type="checkbox"
                  aria-label={`select section ${section.section_index}`}
                  checked={chosen.has(section.section_index)}
                  disabled={section.already_selected}
                  onChange={() => toggle(section.section_index)}
                  className="h-4 w-4 shrink-0 accent-primary"
                />
                <span className="font-semibold text-ink/85">{section.heading ?? <em className="text-ink-muted">preamble</em>}</span>
                <span className="text-[11px] text-ink-muted/60">{section.char_count.toLocaleString()} chars</span>
                {section.suggested_data_type && <Tag>{section.suggested_data_type}</Tag>}
                {section.already_selected && <Tag tone="brand">selected</Tag>}
              </li>
            ))}
          </ul>
          <button
            type="button"
            disabled={busy || chosen.size === 0}
            onClick={() =>
              void run("Add sections", async () => {
                const result = await api.selectSections(id, pdfId, [...chosen]);
                setCandidates(null);
                setChosen(new Set());
                return result;
              })
            }
            className="mt-3 rounded-xl bg-primary px-4.5 py-2.5 text-[13px] font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary"
          >
            Add {chosen.size} selected section{chosen.size === 1 ? "" : "s"}
          </button>
        </>
      )}
    </div>
  );
}

// Translates the two raw backend validation errors the upload endpoint can
// actually raise (PdfTooLargeError / InvalidPdfError, see
// backend/app/services/pdf_sources.py) into plain language. Everything else
// falls through unchanged.
function friendlyUploadError(filename: string, raw: string): string {
  const tooLarge = raw.match(/^PDF is \d+ bytes; the limit is (\d+)$/);
  if (tooLarge) {
    const limitMb = Math.round(Number(tooLarge[1]) / (1024 * 1024));
    return `"${filename}" exceeds the ${limitMb}MB limit — compress it or split into separate files and try again.`;
  }
  if (raw.startsWith("not a valid PDF")) {
    return `"${filename}" doesn't look like a valid PDF — check the file and try again.`;
  }
  return raw;
}

function UploadPdfControl({ id, busy, run }: { id: string; busy: boolean; run: RunFn }) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div>
      <input
        ref={inputRef}
        type="file"
        accept="application/pdf,.pdf"
        className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          void run(`Upload ${file.name}`, async () => {
            try {
              const result = await api.uploadPdf(id, file);
              if (inputRef.current) inputRef.current.value = "";
              return result;
            } catch (exc) {
              const raw = exc instanceof Error ? exc.message : String(exc);
              throw new Error(friendlyUploadError(file.name, raw));
            }
          });
        }}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        className="flex items-center gap-2 whitespace-nowrap rounded-xl border border-dashed border-brand/45 bg-brand/8 px-4.5 py-2.5 text-[13px] font-bold text-brand outline-none hover:bg-brand/15 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-brand"
      >
        <IconUpload className="h-4 w-4" />
        Upload PDF
      </button>
    </div>
  );
}

function PdfsCard({
  id,
  pdfs,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  pdfs: PdfRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<number>;
  onToggle: (sectionId: number) => void;
}) {
  return (
    <section className="rounded-2xl bg-surface overflow-hidden">
      <CardHeader
        title="Uploaded documents"
        subtitle="Brochures and fee schedules we've read for facts."
        right={<UploadPdfControl id={id} busy={busy} run={run} />}
      />
      {pdfs.length === 0 ? (
        <p className="px-6.5 py-6 text-sm text-ink-muted">No PDFs uploaded.</p>
      ) : (
        <div className="flex flex-col">
          {pdfs.map((pdf, pi) => (
            <div key={pdf.pdf_id} className={pi < pdfs.length - 1 ? "border-b border-line/40" : ""}>
              <div className="flex flex-wrap items-center gap-3.5 px-6.5 py-4">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <span className="text-[13.5px] font-semibold text-ink">{pdf.original_filename}</span>
                    <span className="font-mono text-[11px] text-ink-muted/60">{pdf.pdf_id}</span>
                  </div>
                  <span className="mt-0.5 block text-[11px] font-medium text-ink-muted/50">
                    PDF only · max 25 MB · sections are selected for scraping after upload
                  </span>
                </div>
                <StatusPill status={pdf.status} />
                {pdf.status === "active" ? (
                  <SmallButton
                    label="Remove"
                    severity="destructive"
                    disabled={busy}
                    onClick={() =>
                      confirmAction({
                        description:
                          "Remove this PDF? Its staged chunks are retired (restorable, not deleted).",
                        confirmLabel: "Remove",
                        onConfirm: () => run("Remove PDF", () => api.removePdf(id, pdf.pdf_id)),
                      })
                    }
                  />
                ) : (
                  <SmallButton
                    label="Restore"
                    severity="ghost"
                    disabled={busy}
                    onClick={() => run("Restore PDF", () => api.restorePdf(id, pdf.pdf_id))}
                  />
                )}
              </div>
              {pdf.status === "active" && (
                <div className="px-6.5 pb-4">
                  <SectionReviewPanel id={id} pdfId={pdf.pdf_id} busy={busy} run={run} />
                </div>
              )}
              {pdf.sections.length > 0 && (
                <div className="flex flex-col">
                  <div className="grid grid-cols-[24px_28px_1fr_130px_90px_90px] gap-3.5 border-y border-line/30 px-6.5 py-2.5 text-[10.5px] font-bold uppercase tracking-wide text-ink-muted/50">
                    <span />
                    <span>#</span>
                    <span>Heading</span>
                    <span>Type</span>
                    <span>Status</span>
                    <span className="text-right">Actions</span>
                  </div>
                  {pdf.sections.map((section, si) => (
                    <div
                      key={section.id}
                      className={`grid grid-cols-[24px_28px_1fr_130px_90px_90px] items-center gap-3.5 px-6.5 py-3 ${si < pdf.sections.length - 1 ? "border-b border-line/20" : ""}`}
                    >
                      <span>
                        {section.status === "active" && pdf.status === "active" && (
                          <input
                            type="checkbox"
                            aria-label={`select section ${section.section_index} for scrape`}
                            checked={selected.has(section.id)}
                            onChange={() => onToggle(section.id)}
                            className="h-4 w-4 accent-primary"
                          />
                        )}
                      </span>
                      <span className="font-mono text-[11px] text-ink-muted/60">{section.section_index}</span>
                      <span className="truncate text-xs text-ink/85">
                        {section.heading ?? <em className="text-ink-muted">preamble</em>}
                      </span>
                      <span>
                        {section.data_type ? (
                          <Tag>{section.data_type}</Tag>
                        ) : (
                          <span className="text-[11px] text-ink-muted/50">untagged</span>
                        )}
                      </span>
                      <StatusPill status={section.status} />
                      <div className="text-right">
                        {section.status === "active" ? (
                          <SmallButton
                            label="Remove"
                            severity="destructive"
                            disabled={busy}
                            onClick={() => run("Remove section", () => api.removeSection(id, pdf.pdf_id, section.id))}
                          />
                        ) : (
                          <SmallButton
                            label="Restore"
                            severity="ghost"
                            disabled={busy}
                            onClick={() => run("Restore section", () => api.restoreSection(id, pdf.pdf_id, section.id))}
                          />
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
