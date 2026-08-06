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
import { useBreadcrumb } from "@/components/TopBar";

// text/bg are literal Tailwind classes (not built from a template
// expression) precomputed here -- the SAME hexToRgba(hex, 0.1) math this
// used to compute at render time via inline style, just baked into the
// source so Tailwind's static scanner picks it up despite the color being
// chosen dynamically by hash at render time.
const ACCENTS = [
  { text: "text-[#2563c9]", bg: "bg-[rgba(37,99,201,0.1)]" },
  { text: "text-[#0d9488]", bg: "bg-[rgba(13,148,136,0.1)]" },
  { text: "text-[#7c3aed]", bg: "bg-[rgba(124,58,237,0.1)]" },
  { text: "text-[#db2777]", bg: "bg-[rgba(219,39,119,0.1)]" },
  { text: "text-[#c2810b]", bg: "bg-[rgba(194,129,11,0.1)]" },
  { text: "text-[#0e7490]", bg: "bg-[rgba(14,116,144,0.1)]" },
] as const;

function hashAccent(id: string): (typeof ACCENTS)[number] {
  let hash = 0;
  for (let i = 0; i < id.length; i++) hash = (hash * 31 + id.charCodeAt(i)) | 0;
  return ACCENTS[Math.abs(hash) % ACCENTS.length];
}

function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "··";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

function LoadingState() {
  return (
    <div className="flex flex-col items-center justify-center gap-4 rounded-xl bg-white border border-[#E4E7EF] px-6 py-24 text-center">
      <span className="h-9 w-9 animate-spin rounded-full border-[3px] border-[#E4E7EF] border-t-[#17356E]" />
      <p className="text-sm font-medium text-[#6B7688]">Loading university details…</p>
    </div>
  );
}

export default function UniversityDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const [detail, setDetail] = useState<UniversityDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<
    { type: ResultTier; title: string; detail?: string } | null
  >(null);
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState<"scrape" | "cutover" | null>(null);
  const [gone, setGone] = useState(false);
  const [selectedUrlIds, setSelectedUrlIds] = useState<Set<number>>(new Set());
  const [selectedSectionIds, setSelectedSectionIds] = useState<Set<number>>(new Set());
  const selectedCount = selectedUrlIds.size + selectedSectionIds.size;
  const abortRef = useRef<AbortController>(new AbortController());
  const { setCrumb } = useBreadcrumb();

  useEffect(() => {
    const controller = abortRef.current;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (detail) {
      setCrumb(detail.metadata.university_name);
    }
  }, [detail, setCrumb]);

  function toggleIn(set: Set<number>, val: number): Set<number> {
    const next = new Set(set);
    if (next.has(val)) next.delete(val);
    else next.add(val);
    return next;
  }

  const refresh = useCallback(async () => {
    try {
      const d = await api.getUniversity(id);
      setDetail(d);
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
          detail: "This is taking longer than expected — it may still finish in the background.",
        });
      }
      await refresh();
    } catch (exc) {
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

  const accent = hashAccent(id);

  if (gone) {
    return (
      <div className="w-full max-w-[1080px] mx-auto px-[clamp(16px,3vw,32px)] pt-[clamp(18px,2.5vw,30px)] pb-[72px]">
        <div className="flex flex-col items-center gap-4 rounded-xl bg-white border border-[#E4E7EF] px-6 py-16 text-center">
          <span className="flex h-14 w-14 items-center justify-center rounded-full bg-[#0D9488]/15 text-[#0D9488]">
            <IconCheck className="h-6 w-6" />
          </span>
          <p className="max-w-sm text-sm font-medium text-[#6B7688]">
            {banner?.title ?? "This university was deleted."}
          </p>
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#0F2450] px-5 py-3 text-sm font-semibold text-white hover:bg-[#17356E]"
          >
            Back to universities
          </Link>
        </div>
      </div>
    );
  }

  const flaggedCount = detail?.chunks?.flagged ?? 0;
  const hasFlagged = flaggedCount > 0;

  return (
    <div className="w-full max-w-[1080px] mx-auto pt-[clamp(18px,2.5vw,30px)] px-[clamp(16px,3vw,32px)] pb-18 flex flex-col gap-4.5">
      {/* Back button */}
      <Link
        href="/"
        className="self-start inline-flex items-center gap-1.75 bg-transparent border-0 p-0 font-sans text-[12.5px] font-semibold text-primary no-underline hover:text-[#0E2450]"
      >
        <IconArrowLeft className="h-[14px] w-[14px]" />
        Back to universities
      </Link>

      {/* Header */}
      {detail && (
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3.5 min-w-65">
            <span
              aria-hidden="true"
              className={`h-11 w-11 flex-none rounded-xl grid place-items-center font-mono text-[13px] font-semibold ${accent.text} ${accent.bg}`}
            >
              {initialsOf(detail.metadata.university_name)}
            </span>
            <div className="min-w-0">
              <h1 className="m-0 font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
                {detail.metadata.university_name}
              </h1>
              <div className="flex flex-wrap items-center gap-2.25 mt-1.5">
                <span className="font-mono text-[11.5px] text-ink-subtle">
                  {id}
                </span>
                {detail.metadata.country && (
                  <>
                    <span className="text-[#D3D9E4]">/</span>
                    <span className="text-[12.5px] font-medium text-ink-muted">
                      {detail.metadata.country}
                    </span>
                  </>
                )}
                {hasFlagged && (
                  <span className="inline-flex items-center gap-1.25 text-[11.5px] font-semibold text-status-amber bg-status-amber-bg rounded-full py-0.75 px-2.25">
                    <span className="h-1.25 w-1.25 rounded-full bg-health-amber" />
                    {flaggedCount} flagged
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Action buttons */}
          <div className="flex flex-wrap gap-2">
            {selectedCount > 0 && (
              <button
                type="button"
                disabled={busy}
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
                className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-primary-border bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy ? "opacity-50" : "opacity-100"}`}
              >
                {busyAction === "scrape" ? (
                  <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
                ) : (
                  <IconRefresh className="h-3.5 w-3.5" />
                )}
                Refresh selected ({selectedCount})
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => runTask("Refresh data", "scrape", () => api.scrape(id), SCRAPE_MAX_POLL_ATTEMPTS, formatScrapeResult)}
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-primary-border bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy ? "opacity-50" : "opacity-100"}`}
            >
              {busyAction === "scrape" ? (
                <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
              ) : (
                <IconRefresh className="h-3.5 w-3.5" />
              )}
              Get latest data
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                runTask("Publish updates", "cutover", () => api.cutover(id), CUTOVER_MAX_POLL_ATTEMPTS, formatCutoverResult)
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-transparent bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#17356E] ${busy ? "opacity-50" : "opacity-100"}`}
              style-hover="box-shadow:0 4px 12px rgba(15,36,80,.28)"
            >
              {busyAction === "cutover" ? (
                <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
              ) : (
                <IconPublish className="h-3.5 w-3.5" />
              )}
              Publish updates
            </button>
            {detail.metadata.data_source === "excel_import" && detail.excel_chunks_live > 0 && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  confirmAction({
                    description: `Remove the imported Excel data for ${detail.metadata.university_name}? Its excel-sourced content will be flagged for removal (permanently deleted on the next Clean up) — real scraped content added since then is not affected.`,
                    confirmLabel: "Remove Excel data",
                    onConfirm: () => run("Remove Excel data", () => api.removeExcelData(id)),
                  })
                }
                className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-[#F2D08A] bg-health-amber/12 text-status-amber font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${busy ? "opacity-50" : "opacity-100"}`}
              >
                <IconCleanUp className="h-3.5 w-3.5" />
                Remove Excel data
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                confirmAction({
                  description: `Clean up old content for ${detail.metadata.university_name}? Content that's already been replaced or removed will be permanently deleted. This can't be undone.`,
                  confirmLabel: "Clean up",
                  onConfirm: () => run("Clean up", () => api.purge(id)),
                })
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
                flaggedCount > 0 ? "border-[#F2D08A] bg-health-amber/12 text-status-amber" : "border-line bg-white text-ink-nav"
              } ${busy ? "opacity-50" : "opacity-100"}`}
            >
              <IconCleanUp className="h-3.5 w-3.5" />
              Clean up
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                confirmAction({
                  description: `Permanently delete ${detail.metadata.university_name} and everything stored for it? This can't be undone.`,
                  confirmLabel: "Delete",
                  onConfirm: () => run("Delete", () => api.deleteUniversity(id), { removesEntity: true }),
                })
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-status-red-line bg-white text-status-red font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[rgba(225,29,72,.06)] ${busy ? "opacity-50" : "opacity-100"}`}
            >
              <IconTrash className="h-3.5 w-3.5" />
              Delete
            </button>
          </div>
        </div>
      )}

      {/* Banner -- literal per-type classes (not a template expression) so
          the static scanner picks them up despite banner.type being chosen
          at render time. Note the icon's own color intentionally differs
          from the text color in the "pending" case (health-amber icon,
          status-amber text) -- an existing distinction in this banner,
          preserved as-is, not unified with the Banner component on /alumni. */}
      {banner && (() => {
        const c =
          banner.type === "success"
            ? { border: "border-brand/30", bg: "bg-brand/10", iconBg: "bg-brand/25", iconColor: "text-brand-tint", textColor: "text-brand-tint" }
            : banner.type === "pending"
              ? { border: "border-health-amber/30", bg: "bg-health-amber/10", iconBg: "bg-health-amber/25", iconColor: "text-health-amber", textColor: "text-status-amber" }
              : { border: "border-status-red/30", bg: "bg-status-red/10", iconBg: "bg-status-red/25", iconColor: "text-status-red-tint", textColor: "text-status-red-tint" };
        return (
          <div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 ${c.border} ${c.bg}`}>
            <span className={`h-7 w-7 shrink-0 rounded-full flex items-center justify-center ${c.iconBg} ${c.iconColor}`}>
              {banner.type === "success" ? (
                <IconCheck className="h-3.5 w-3.5" />
              ) : (
                <IconX className="h-3.5 w-3.5" />
              )}
            </span>
            <div className={`flex-1 ${c.textColor}`}>
              <p className="text-[13px] font-bold m-0">{banner.title}</p>
              {banner.detail && (
                <p className="mt-0.75 text-[12px] font-medium opacity-85">
                  {banner.detail}
                </p>
              )}
            </div>
            <button
              type="button"
              onClick={() => setBanner(null)}
              aria-label="Dismiss"
              className="h-6 w-6 shrink-0 flex items-center justify-center rounded-md bg-transparent border-0 cursor-pointer opacity-60 hover:opacity-100"
            >
              <IconX className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })()}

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

const ALL_REQUIREMENT_FIELD_KEYS = [
  ...NUMERIC_REQUIREMENT_FIELDS.map((f) => f.key),
  ...TRI_STATE_REQUIREMENT_FIELDS.map((f) => f.key),
  ...ARRAY_REQUIREMENT_FIELDS.map((f) => f.key),
  ...TEXT_REQUIREMENT_FIELDS.map((f) => f.key),
];

function requirementCompleteness(metadata: UniversityMetadata): {
  confirmedCount: number;
  totalCount: number;
  percent: number;
} {
  const totalCount = ALL_REQUIREMENT_FIELD_KEYS.length;
  const confirmedCount = ALL_REQUIREMENT_FIELD_KEYS.filter((key) => metadata[key] !== null).length;
  return { confirmedCount, totalCount, percent: Math.round((100 * confirmedCount) / totalCount) };
}

function triStateToInput(value: boolean | null): string {
  if (value === true) return "true";
  if (value === false) return "false";
  return "";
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

  const { confirmedCount, totalCount } = requirementCompleteness(metadata);
  const unverifiedCount = totalCount - confirmedCount;

  // Same verified/unverified color pair reused identically across all 4
  // field-type blocks below -- centralized once instead of recomputing the
  // same 3 classes 4 times. borderColor/bgColor have no matching design
  // token (arbitrary values); note/dot map onto existing status-green /
  // status-amber tokens exactly.
  function fieldClasses(verified: boolean) {
    return {
      input: verified ? "border-[#BFE3D3] bg-[#F6FCF9]" : "border-[#EADFC4] bg-[#FFFDF7]",
      note: verified ? "text-status-green" : "text-status-amber",
      dot: verified ? "bg-status-green-dot" : "bg-health-amber",
    };
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      {/* Card header */}
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div className="min-w-55">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Admission requirements &amp; costs
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint text-pretty">
            What students need to qualify, and what it costs — shown to students once confirmed.
          </div>
        </div>
        <div
          className={`ml-auto inline-flex items-center gap-1.75 text-[12px] font-semibold whitespace-nowrap ${
            unverifiedCount === 0 ? "text-status-green" : "text-status-amber"
          }`}
        >
          <span className={`h-1.5 w-1.5 rounded-full ${unverifiedCount === 0 ? "bg-status-green-dot" : "bg-health-amber"}`} />
          {unverifiedCount === 0
            ? "All fields confirmed"
            : `${unverifiedCount} field${unverifiedCount === 1 ? "" : "s"} need your review`}
        </div>
      </div>

      {/* Fields */}
      <div className="p-5 grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-4">
        {NUMERIC_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <input
                type="number"
                step={field.step}
                min={field.min}
                max={field.max}
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified"
                className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              />
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TRI_STATE_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <select
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                className={`w-full h-9.5 px-2.5 rounded-[7px] border font-sans text-[13px] text-ink outline-none cursor-pointer focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              >
                <option value="">Not yet verified</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {ARRAY_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <input
                type="text"
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified (comma-separated)"
                className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              />
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TEXT_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5 col-span-full">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <div className="max-w-[420px]">
                <input
                  type="text"
                  value={values[field.key] ?? ""}
                  onChange={(e) => markTouched(field.key, e.target.value)}
                  placeholder="https://university.edu/apply"
                  className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
                />
                {!touched.has(field.key) && (
                  <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium mt-1.5 ${fc.note}`}>
                    <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                    {verified ? "Confirmed by you" : "Not yet verified"}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {formError && (
        <p className="px-5 text-[13px] text-status-red-tint">{formError}</p>
      )}

      {/* Footer */}
      <div className="py-3.5 px-5 border-t border-[#EEF0F5] bg-surface-subtle flex flex-wrap items-center gap-3.5">
        <div className="flex-[1_1_300px] text-[11.5px] leading-[1.55] text-ink-faint text-pretty">
          Editing here overrides what we pulled automatically. It&apos;s recorded separately from
          scrape-confirmed values, but counts as confirmed either way.
        </div>
        <button
          type="button"
          disabled={busy || touched.size === 0}
          onClick={() => {
            setFormError(null);
            const patch = buildPatch();
            if (patch === null) return;
            void run("Save requirements", () => api.updateRequirements(id, patch));
          }}
          className={`h-9.5 px-4 rounded-[7px] border border-transparent bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#17356E] ${
            busy || touched.size === 0 ? "opacity-45" : "opacity-100"
          }`}
        >
          Save changes{touched.size > 0 ? ` (${touched.size})` : ""}
        </button>
      </div>
    </section>
  );
}

const CHUNK_TILES: {
  key: keyof UniversityDetail["chunks"];
  label: string;
  dotClassName: string;
  textClassName: string;
}[] = [
  { key: "scraped", label: "Live", dotClassName: "bg-status-green-dot", textClassName: "text-status-green" },
  { key: "staging", label: "Staging (awaiting cutover)", dotClassName: "bg-brand", textClassName: "text-brand" },
  { key: "flagged", label: "Flagged (awaiting purge)", dotClassName: "bg-health-amber", textClassName: "text-status-amber" },
  { key: "superseded", label: "Superseded (awaiting purge)", dotClassName: "bg-[#C2810B]", textClassName: "text-status-amber" },
  { key: "orphaned", label: "Orphaned (no vector)", dotClassName: "bg-status-red", textClassName: "text-status-red" },
  { key: "purge_failed", label: "Purge retry pending", dotClassName: "bg-[#DB2777]", textClassName: "text-status-red" },
];

function ChunksCard({ detail }: { detail: UniversityDetail }) {
  const c = detail.chunks;
  const total = c.scraped + c.staging + c.flagged + c.superseded + c.orphaned + c.purge_failed;
  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Processed content
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          The pieces of text we&apos;ve broken this site into for matching, by state.
        </div>
      </div>
      {total === 0 ? (
        <p className="p-5 text-[13px] text-ink-muted">
          No chunks yet — run a scrape.
        </p>
      ) : (
        <div className="py-4.5 px-5 grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-3">
          {CHUNK_TILES.map((tile) => (
            <div
              key={tile.key}
              className="border border-[#E9EDF5] rounded-badge py-3 px-3.25 bg-surface-subtle"
            >
              <div className="flex items-center gap-1.75">
                <span className={`h-1.5 w-1.5 flex-none rounded-full ${tile.dotClassName}`} />
                <span className="text-[11px] font-semibold text-ink-muted text-pretty">
                  {tile.label}
                </span>
              </div>
              <div className={`mt-1.75 font-display text-[20px] font-bold tracking-[-0.03em] text-ink-strong`}>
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
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editValue, setEditValue] = useState("");

  function resolve(fieldId: number, action: "keep" | "accept" | "edit", value?: unknown) {
    void run("Field resolved", () => api.resolveDeltaField(id, fieldId, action, value));
    setEditingId(null);
  }

  if (fields.length === 0 && !latestError) {
    return (
      <section className="bg-white border border-line rounded-xl overflow-hidden">
        <div className="py-4 px-5 border-b border-[#EEF0F5]">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Fact-check review
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Flags raised when something looks off or out of date — pick which value to keep.
          </div>
        </div>
        <div className="py-5.5 px-5 flex items-center gap-2.25">
          <span className="h-1.5 w-1.5 rounded-full bg-status-green-dot" />
          <span className="text-[12.5px] text-ink-muted">
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      </section>
    );
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Fact-check review
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Flags raised when something looks off or out of date — pick which value to keep.
        </div>
      </div>
      {latestError && (
        <div className="mt-4 mx-5 flex items-start gap-2.5 rounded-badge border border-status-red/30 bg-status-red/10 py-3 px-3.5 text-[12px] font-medium text-status-red-tint">
          <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            We couldn&apos;t check this university for updates last time: {latestError} — re-scrape
            to retry.
          </span>
        </div>
      )}
      {fields.length === 0 ? (
        <div className="py-5.5 px-5 flex items-center gap-2.25">
          <span className="h-1.5 w-1.5 rounded-full bg-status-green-dot" />
          <span className="text-[12.5px] text-ink-muted">
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      ) : (
        <div className="flex flex-col">
          {fields.map((field, i) => {
            const isNew = field.current === null;
            const isEditing = editingId === field.id;
            return (
              <div
                key={field.id}
                className={`flex flex-wrap items-center gap-4 py-3.5 px-5 ${i > 0 ? "border-t border-[rgba(228,231,239,.40)]" : ""}`}
              >
                <div className="flex items-center gap-2">
                  <span className={`h-1.5 w-1.5 rounded-full ${isNew ? "bg-brand" : "bg-health-amber"}`} />
                  <span className="font-mono text-[12px] font-semibold text-ink/85">
                    {field.field_name}
                  </span>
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
                      className="w-32 h-8 rounded-[7px] border border-primary bg-white px-2.5 text-[13px] text-ink outline-none"
                    />
                  ) : (
                    <span className="rounded-[7px] bg-navy-deep/10 py-1 px-2.5 text-[13px] font-semibold text-navy-deep">
                      {String(field.proposed)}
                    </span>
                  )}
                </div>
                <div className="ml-auto flex flex-wrap gap-1.5">
                  {isEditing ? (
                    <>
                      <SmallButton
                        label="Save"
                        onClick={() => resolve(field.id, "edit", editValue)}
                        disabled={busy}
                        className="bg-navy-deep text-white border border-transparent"
                      />
                      <SmallButton
                        label="Cancel"
                        onClick={() => setEditingId(null)}
                        className="bg-transparent text-ink-muted border border-line"
                      />
                    </>
                  ) : (
                    <>
                      <SmallButton
                        label="Keep current"
                        onClick={() => resolve(field.id, "keep")}
                        disabled={busy}
                        className="bg-transparent text-ink-muted border border-line"
                      />
                      <SmallButton
                        label="Accept"
                        onClick={() => resolve(field.id, "accept")}
                        disabled={busy}
                        className="bg-navy-deep text-white border border-transparent"
                      />
                      <SmallButton
                        label="Edit"
                        icon={<IconEdit className="h-3 w-3" />}
                        onClick={() => {
                          setEditValue(String(field.proposed));
                          setEditingId(field.id);
                        }}
                        disabled={busy}
                        className="bg-transparent text-primary border border-primary/40"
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

function SmallButton({
  label,
  icon,
  onClick,
  disabled,
  className,
}: {
  label: string;
  icon?: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-[11.5px] font-semibold font-sans cursor-pointer ${
        disabled ? "opacity-50" : "opacity-100"
      } ${className ?? ""}`}
    >
      {icon}
      {label}
    </button>
  );
}

function StatusPill({ status }: { status: string }) {
  const active = status === "active";
  return (
    <span
      className={`inline-flex items-center gap-1.25 text-[11px] font-semibold whitespace-nowrap rounded-full py-0.75 px-2.25 ${
        active ? "text-status-green bg-status-green-bg" : "text-status-red bg-status-red/6"
      }`}
    >
      <span className={`h-1.25 w-1.25 rounded-full ${active ? "bg-status-green-dot" : "bg-status-red"}`} />
      {active ? "Active" : status.charAt(0).toUpperCase() + status.slice(1)}
    </span>
  );
}

function Tag({ tone = "amber", children }: { tone?: "amber" | "brand"; children: React.ReactNode }) {
  return (
    <span
      className={`self-start whitespace-nowrap rounded-full py-0.5 px-2 text-[10.5px] font-semibold font-mono ${
        tone === "brand" ? "text-brand bg-brand/10" : "text-status-amber bg-status-amber-bg"
      }`}
    >
      {children}
    </span>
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
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Approved web pages
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Pages we&apos;re allowed to read from for this university.
        </div>
      </div>
      {whitelist.length > 0 && (
        <div className="flex flex-col">
          {whitelist.map((row, i) => (
            <div
              key={row.id}
              className={`flex flex-wrap items-center gap-3 py-3 px-5 ${i < whitelist.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
            >
              {row.status === "active" && (
                <input
                  type="checkbox"
                  aria-label={`select ${row.url} for scrape`}
                  checked={selected.has(row.id)}
                  onChange={() => onToggle(row.id)}
                  className="h-3.75 w-3.75 flex-none accent-primary cursor-pointer"
                />
              )}
              <span className="flex-[1_1_260px] min-w-0 font-mono text-[11.5px] text-[#2563C9] overflow-hidden text-ellipsis whitespace-nowrap">
                {row.url}
              </span>
              {row.last_scrape_error && (
                <span className="text-[11px] text-status-red-tint">
                  last scrape failed: {row.last_scrape_error}
                </span>
              )}
              <StatusPill status={row.status} />
              {row.status === "active" ? (
                <SmallButton
                  label="Remove"
                  onClick={() =>
                    confirmAction({
                      description:
                        "Remove this link? Its live chunks are flagged immediately and staged chunks are retired (restorable, not deleted).",
                      confirmLabel: "Remove",
                      onConfirm: () => run("Remove link", () => api.removeUrl(id, row.id)),
                    })
                  }
                  disabled={busy}
                  className="bg-white text-status-red border border-status-red-line"
                />
              ) : (
                <SmallButton
                  label="Restore"
                  onClick={() => run("Restore link", () => api.restoreUrl(id, row.id))}
                  disabled={busy}
                  className="bg-transparent text-ink-muted border border-line"
                />
              )}
            </div>
          ))}
        </div>
      )}
      <div className="py-4.5 px-5 bg-surface-subtle border-t border-[#EEF0F5]">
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
      <div className="text-[13px] font-semibold text-ink-strong">Find more pages</div>
      <div className="mt-0.75 mb-3 text-[12px] text-ink-faint">
        Give us a starting address and we&apos;ll suggest more pages from the same site.
      </div>
      <div className="flex flex-wrap gap-2.5 mb-2.5">
        <input
          value={siteUrl}
          onChange={(e) => setSiteUrl(e.target.value)}
          placeholder="https://university.ac.uk"
          className="flex-[1_1_240px] min-w-45 h-9.5 px-3 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
        />
        <input
          value={keywords}
          onChange={(e) => setKeywords(e.target.value)}
          placeholder="keywords, comma-separated (max 5)"
          className="flex-[1_1_220px] min-w-45 h-9.5 px-3 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
        />
        <button
          type="button"
          onClick={() => void discover()}
          disabled={discovering || siteUrl.trim() === ""}
          className={`h-9.5 px-4 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
            discovering || siteUrl.trim() === "" ? "opacity-50" : "opacity-100"
          }`}
        >
          {discovering ? "Discovering…" : "Discover"}
        </button>
      </div>
      {discoverError && (
        <p className="text-[12px] font-medium text-status-red-tint mb-2.5">
          {discoverError}
        </p>
      )}
      {stale.length > 0 && (
        <div className="rounded-badge border border-status-red/30 bg-status-red/10 p-3.5 mb-2.5">
          <div className="text-[12px] font-bold text-status-red-tint mb-2.5">
            Stale whitelisted links — direct probe confirmed they are gone
          </div>
          <div className="flex flex-col gap-2">
            {stale.map((link) => (
              <div
                key={link.id}
                className="flex flex-wrap items-center gap-2.5 text-[12px]"
              >
                <span className="whitespace-nowrap rounded-full py-0.5 px-2 text-[10.5px] font-semibold text-status-red bg-status-red/12">
                  {link.reason}
                </span>
                <span className="font-mono text-[11px] text-ink-muted break-all">
                  {link.url}
                </span>
                <div className="ml-auto">
                  <SmallButton
                    label="Remove"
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
                    disabled={busy}
                    className="bg-white text-status-red border border-status-red-line"
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {candidates && (
        <>
          <div className="border border-[#E9EDF5] rounded-badge bg-white max-h-57.5 overflow-y-auto mb-2.5">
            {candidates.map((link) => (
              <label
                key={link.normalized_url}
                className="flex items-start gap-2.75 py-2.75 px-3.25 border-b border-[#F2F4F8] cursor-pointer hover:bg-[#F8FAFD]"
              >
                <input
                  type="checkbox"
                  checked={selected.has(link.url)}
                  disabled={link.already_whitelisted}
                  onChange={() => toggle(link.url)}
                  className="mt-0.5 h-3.75 w-3.75 accent-primary cursor-pointer"
                />
                <span className="min-w-0 flex flex-col gap-1.25">
                  <span className="font-mono text-[11.5px] text-ink-nav break-all">
                    {link.url}
                  </span>
                  {link.suggested_data_type && <Tag>{link.suggested_data_type}</Tag>}
                  {link.already_whitelisted && <Tag tone="brand">whitelisted</Tag>}
                </span>
              </label>
            ))}
          </div>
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
            className={`h-8.5 px-3.5 rounded-[7px] border-0 font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
              selected.size > 0 ? "bg-navy-deep text-white" : "bg-[#EEF0F5] text-[#A7AEBC]"
            } ${busy ? "opacity-50" : "opacity-100"}`}
          >
            Add {selected.size} selected to approved list
          </button>
        </>
      )}
    </div>
  );
}

function SectionReviewPanel({ id, pdfId, busy, run, onClose }: { id: string; pdfId: string; busy: boolean; run: RunFn; onClose: () => void }) {
  const [candidates, setCandidates] = useState<SectionCandidate[] | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  useEffect(() => {
    void review();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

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
    <div className="rounded-badge border border-[#E9EDF5] bg-surface-subtle overflow-hidden">
      <div className="py-3 px-3.5 border-b border-[#EEF0F5] text-[12px] text-ink-faint">
        Heading-split candidates — pick the ones worth scraping.
      </div>
      <div className="max-h-60 overflow-y-auto">
        {reviewError && (
          <p className="py-2.5 px-3.5 text-[12px] text-status-red-tint">{reviewError}</p>
        )}
        {candidates && candidates.length === 0 && (
          <p className="py-2.5 px-3.5 text-[12px] text-ink-muted">
            No sections found in this PDF.
          </p>
        )}
        {candidates &&
          candidates.map((section) => (
            <label
              key={section.section_index}
              className="flex items-center gap-2.75 py-2.75 px-3.5 border-b border-[#F2F4F8] cursor-pointer hover:bg-[#F4F7FC]"
            >
              <input
                type="checkbox"
                aria-label={`select section ${section.section_index}`}
                checked={chosen.has(section.section_index)}
                disabled={section.already_selected}
                onChange={() => toggle(section.section_index)}
                className="h-3.75 w-3.75 accent-primary cursor-pointer"
              />
              <span className="flex-1 min-w-0 text-[12.5px] text-ink text-pretty">
                {section.heading ?? <em className="text-ink-muted">preamble</em>}
              </span>
              <span className="font-mono text-[11px] text-ink-subtle whitespace-nowrap">
                {section.char_count.toLocaleString()} chars
              </span>
              {section.suggested_data_type && <Tag>{section.suggested_data_type}</Tag>}
              {section.already_selected && <Tag tone="brand">selected</Tag>}
            </label>
          ))}
      </div>
      <div className="py-3 px-3.5">
        <button
          type="button"
          disabled={busy || loading || chosen.size === 0}
          onClick={() =>
            void run("Add sections", async () => {
              const result = await api.selectSections(id, pdfId, [...chosen]);
              setCandidates(null);
              setChosen(new Set());
              onClose();
              return result;
            })
          }
          className={`h-8.5 px-3.5 rounded-[7px] border-0 font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
            chosen.size > 0 ? "bg-navy-deep text-white" : "bg-[#EEF0F5] text-[#A7AEBC]"
          } ${busy || loading ? "opacity-50" : "opacity-100"}`}
        >
          Add {chosen.size} selected section{chosen.size === 1 ? "" : "s"}
        </button>
      </div>
    </div>
  );
}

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
        className={`inline-flex items-center gap-1.5 h-9.5 px-3.5 rounded-[7px] border border-line bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy ? "opacity-50" : "opacity-100"}`}
      >
        <IconUpload className="h-3.5 w-3.5" />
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
  const [reviewOpenPdfId, setReviewOpenPdfId] = useState<string | null>(null);

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      {/* Card header */}
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div className="min-w-50">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Uploaded documents
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Brochures and fee schedules we&apos;ve read for facts.
          </div>
        </div>
        <div className="ml-auto">
          <UploadPdfControl id={id} busy={busy} run={run} />
        </div>
      </div>

      {pdfs.length === 0 ? (
        <p className="p-5 text-[13px] text-ink-muted">No PDFs uploaded.</p>
      ) : (
        pdfs.map((pdf, pi) => (
          <div key={pdf.pdf_id} className={pi < pdfs.length - 1 ? "border-b border-[#EEF0F5]" : ""}>
            {/* PDF info bar */}
            <div className="py-4 px-5 flex flex-wrap items-center gap-3 border-b border-[#EEF0F5]">
              <div className="flex-[1_1_240px] min-w-0">
                <div className="flex flex-wrap items-center gap-2.25">
                  <span className="text-[13px] font-semibold text-ink-strong">
                    {pdf.original_filename}
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle">
                    {pdf.pdf_id}
                  </span>
                </div>
                <div className="mt-1 text-[11.5px] text-[#8A93A3]">
                  PDF only · max 25 MB · sections are selected for scraping after upload
                </div>
              </div>
              <StatusPill status={pdf.status} />
              {pdf.status === "active" && (
                <SmallButton
                  label="Review sections"
                  onClick={() =>
                    setReviewOpenPdfId(reviewOpenPdfId === pdf.pdf_id ? null : pdf.pdf_id)
                  }
                  disabled={busy}
                  className="bg-[#FFFDF7] text-status-amber border border-[#EADFC4]"
                />
              )}
              {pdf.status === "active" ? (
                <SmallButton
                  label="Remove"
                  onClick={() =>
                    confirmAction({
                      description:
                        "Remove this PDF? Its staged chunks are retired (restorable, not deleted).",
                      confirmLabel: "Remove",
                      onConfirm: () => run("Remove PDF", () => api.removePdf(id, pdf.pdf_id)),
                    })
                  }
                  disabled={busy}
                  className="bg-white text-status-red border border-status-red-line"
                />
              ) : (
                <SmallButton
                  label="Restore"
                  onClick={() => run("Restore PDF", () => api.restorePdf(id, pdf.pdf_id))}
                  disabled={busy}
                  className="bg-transparent text-ink-muted border border-line"
                />
              )}
            </div>

            {/* Section review panel */}
            {pdf.status === "active" && reviewOpenPdfId === pdf.pdf_id && (
              <div className="px-5 pb-4">
                <SectionReviewPanel
                  id={id}
                  pdfId={pdf.pdf_id}
                  busy={busy}
                  run={run}
                  onClose={() => setReviewOpenPdfId(null)}
                />
              </div>
            )}

            {/* Sections table */}
            {pdf.sections.length > 0 && (
              <div className="flex flex-col">
                <div className="flex items-center gap-3 py-2.5 px-5 bg-surface-subtle border-b border-[#EEF0F5]">
                  {/* Real fix (2026-08-06): this checkbox column existed
                      before the manual UI edit and fed selectedSectionIds ->
                      "Refresh selected" -> a PDF-section-only selective
                      scrape. The edit dropped the <input> itself from every
                      row here while leaving the onToggle/selected props,
                      the parent state, and the "Refresh selected" button's
                      request-building logic all untouched -- so the
                      capability was never actually removed from the
                      backend/state layer, only the control a user would
                      click was missing from the DOM. */}
                  <span className="w-5" />
                  <span className="w-6.5 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    #
                  </span>
                  <span className="flex-1 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Heading
                  </span>
                  <span className="w-22.5 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Type
                  </span>
                  <span className="w-18 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Status
                  </span>
                  <span className="w-19 text-right text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Actions
                  </span>
                </div>
                {pdf.sections.map((section, si) => (
                  <div
                    key={section.id}
                    className={`flex items-center gap-3 py-3 px-5 hover:bg-[#FBFCFE] ${si < pdf.sections.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
                  >
                    <span className="w-5 flex items-center">
                      {section.status === "active" && pdf.status === "active" && (
                        <input
                          type="checkbox"
                          aria-label={`select section ${section.section_index} for scrape`}
                          checked={selected.has(section.id)}
                          onChange={() => onToggle(section.id)}
                          className="h-3.75 w-3.75 accent-primary cursor-pointer"
                        />
                      )}
                    </span>
                    <span className="w-6.5 font-mono text-[11.5px] text-ink-subtle">
                      {section.section_index}
                    </span>
                    <span className="flex-1 min-w-0 text-[12.5px] text-ink text-pretty">
                      {section.heading ?? <em className="text-ink-muted">preamble</em>}
                    </span>
                    <span className="w-22.5">
                      {section.data_type ? (
                        <Tag>{section.data_type}</Tag>
                      ) : (
                        <span className="text-[11px] text-ink-subtle">untagged</span>
                      )}
                    </span>
                    <span className="w-18">
                      <StatusPill status={section.status} />
                    </span>
                    <span className="w-19 flex justify-end">
                      {section.status === "active" ? (
                        <SmallButton
                          label="Remove"
                          onClick={() =>
                            run("Remove section", () => api.removeSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          className="bg-white text-status-red border border-status-red-line"
                        />
                      ) : (
                        <SmallButton
                          label="Restore"
                          onClick={() =>
                            run("Restore section", () => api.restoreSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          className="bg-transparent text-ink-muted border border-line"
                        />
                      )}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        ))
      )}
    </section>
  );
}
