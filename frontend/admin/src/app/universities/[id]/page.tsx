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

const ACCENTS = [
  "#2563c9",
  "#0d9488",
  "#7c3aed",
  "#db2777",
  "#c2810b",
  "#0e7490",
] as const;

function hexToRgba(hex: string, alpha: number): string {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function hashAccent(id: string): string {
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

  const tint = hexToRgba(accent, 0.1);
  const flaggedCount = detail?.chunks?.flagged ?? 0;
  const hasFlagged = flaggedCount > 0;

  return (
    <div
      style={{
        width: "100%",
        maxWidth: "1080px",
        margin: "0 auto",
        padding: "clamp(18px, 2.5vw, 30px) clamp(16px, 3vw, 32px) 72px",
        display: "flex",
        flexDirection: "column",
        gap: "18px",
      }}
    >
      {/* Back button */}
      <Link
        href="/"
        style={{
          alignSelf: "flex-start",
          display: "inline-flex",
          alignItems: "center",
          gap: "7px",
          background: "transparent",
          border: 0,
          padding: 0,
          fontFamily: "var(--font-sans)",
          fontSize: "12.5px",
          fontWeight: 600,
          color: "#17356E",
          textDecoration: "none",
        }}
        className="hover:text-[#0E2450]"
      >
        <IconArrowLeft className="h-[14px] w-[14px]" />
        Back to universities
      </Link>

      {/* Header */}
      {detail && (
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "flex-start",
            justifyContent: "space-between",
            gap: "16px",
          }}
        >
          <div style={{ display: "flex", alignItems: "flex-start", gap: "14px", minWidth: "260px" }}>
            <span
              aria-hidden="true"
              style={{
                width: "44px",
                height: "44px",
                flex: "0 0 auto",
                borderRadius: "12px",
                display: "grid",
                placeItems: "center",
                fontFamily: "var(--font-mono)",
                fontSize: "13px",
                fontWeight: 600,
                background: tint,
                color: accent,
              }}
            >
              {initialsOf(detail.metadata.university_name)}
            </span>
            <div style={{ minWidth: 0 }}>
              <h1
                style={{
                  margin: 0,
                  fontFamily: "var(--font-display)",
                  fontSize: "clamp(22px, 2.6vw, 27px)",
                  fontWeight: 700,
                  letterSpacing: "-0.035em",
                  color: "#0C1730",
                  lineHeight: 1.12,
                  textWrap: "pretty",
                }}
              >
                {detail.metadata.university_name}
              </h1>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  gap: "9px",
                  marginTop: "6px",
                }}
              >
                <span style={{ fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#9AA3B2" }}>
                  {id}
                </span>
                {detail.metadata.country && (
                  <>
                    <span style={{ color: "#D3D9E4" }}>/</span>
                    <span style={{ fontSize: "12.5px", fontWeight: 500, color: "#6B7688" }}>
                      {detail.metadata.country}
                    </span>
                  </>
                )}
                {hasFlagged && (
                  <span
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "5px",
                      fontSize: "11.5px",
                      fontWeight: 600,
                      color: "#96620A",
                      background: "rgba(245,158,11,0.13)",
                      borderRadius: "999px",
                      padding: "3px 9px",
                    }}
                  >
                    <span style={{ width: "5px", height: "5px", borderRadius: "999px", background: "#F59E0B" }} />
                    {flaggedCount} flagged
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Action buttons */}
          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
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
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: "6px",
                  height: "34px",
                  padding: "0 12px",
                  borderRadius: "7px",
                  border: "1px solid #D6DEEF",
                  background: "#fff",
                  color: "#17356E",
                  fontFamily: "var(--font-sans)",
                  fontSize: "12.5px",
                  fontWeight: 600,
                  cursor: "pointer",
                  opacity: busy ? 0.5 : 1,
                }}
                className="hover:bg-[#EEF2FB] hover:border-[#B9C7E6]"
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
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                height: "34px",
                padding: "0 12px",
                borderRadius: "7px",
                border: "1px solid #D6DEEF",
                background: "#fff",
                color: "#17356E",
                fontFamily: "var(--font-sans)",
                fontSize: "12.5px",
                fontWeight: 600,
                cursor: "pointer",
                opacity: busy ? 0.5 : 1,
              }}
              className="hover:bg-[#EEF2FB] hover:border-[#B9C7E6]"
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
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                height: "34px",
                padding: "0 12px",
                borderRadius: "7px",
                border: "1px solid transparent",
                background: "#0F2450",
                color: "#fff",
                fontFamily: "var(--font-sans)",
                fontSize: "12.5px",
                fontWeight: 600,
                cursor: "pointer",
                opacity: busy ? 0.5 : 1,
              }}
              className="hover:bg-[#17356E]"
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
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: "6px",
                  height: "34px",
                  padding: "0 12px",
                  borderRadius: "7px",
                  border: "1px solid #F2D08A",
                  background: "rgba(245,158,11,.12)",
                  color: "#96620A",
                  fontFamily: "var(--font-sans)",
                  fontSize: "12.5px",
                  fontWeight: 600,
                  cursor: "pointer",
                  opacity: busy ? 0.5 : 1,
                }}
                className="hover:brightness-[.97]"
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
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                height: "34px",
                padding: "0 12px",
                borderRadius: "7px",
                border: flaggedCount > 0 ? "1px solid #F2D08A" : "1px solid #E4E7EF",
                background: flaggedCount > 0 ? "rgba(245,158,11,.12)" : "#fff",
                color: flaggedCount > 0 ? "#96620A" : "#4A5567",
                fontFamily: "var(--font-sans)",
                fontSize: "12.5px",
                fontWeight: 600,
                cursor: "pointer",
                opacity: busy ? 0.5 : 1,
              }}
              className="hover:brightness-[.97]"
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
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                height: "34px",
                padding: "0 12px",
                borderRadius: "7px",
                border: "1px solid #F3C7CE",
                background: "#fff",
                color: "#E11D48",
                fontFamily: "var(--font-sans)",
                fontSize: "12.5px",
                fontWeight: 600,
                cursor: "pointer",
                opacity: busy ? 0.5 : 1,
              }}
              className="hover:bg-[rgba(225,29,72,.06)]"
            >
              <IconTrash className="h-3.5 w-3.5" />
              Delete
            </button>
          </div>
        </div>
      )}

      {/* Banner */}
      {banner && (
        <div
          style={{
            display: "flex",
            alignItems: "flex-start",
            gap: "10px",
            borderRadius: "12px",
            border: `1px solid ${
              banner.type === "success"
                ? "rgba(13,148,136,.30)"
                : banner.type === "pending"
                  ? "rgba(245,158,11,.30)"
                  : "rgba(225,29,72,.30)"
            }`,
            padding: "14px 16px",
            background:
              banner.type === "success"
                ? "rgba(13,148,136,.10)"
                : banner.type === "pending"
                  ? "rgba(245,158,11,.10)"
                  : "rgba(225,29,72,.10)",
          }}
        >
          <span
            style={{
              width: "28px",
              height: "28px",
              flexShrink: 0,
              borderRadius: "999px",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              background:
                banner.type === "success"
                  ? "rgba(13,148,136,.25)"
                  : banner.type === "pending"
                    ? "rgba(245,158,11,.25)"
                    : "rgba(225,29,72,.25)",
              color:
                banner.type === "success"
                  ? "#0F766E"
                  : banner.type === "pending"
                    ? "#F59E0B"
                    : "#9F1239",
            }}
          >
            {banner.type === "success" ? (
              <IconCheck className="h-3.5 w-3.5" />
            ) : (
              <IconX className="h-3.5 w-3.5" />
            )}
          </span>
          <div
            style={{
              flex: 1,
              color:
                banner.type === "success"
                  ? "#0F766E"
                  : banner.type === "pending"
                    ? "#96620A"
                    : "#9F1239",
            }}
          >
            <p style={{ fontSize: "13px", fontWeight: 700, margin: 0 }}>{banner.title}</p>
            {banner.detail && (
              <p style={{ marginTop: "3px", fontSize: "12px", fontWeight: 500, opacity: 0.85 }}>
                {banner.detail}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            aria-label="Dismiss"
            style={{
              width: "24px",
              height: "24px",
              flexShrink: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              borderRadius: "6px",
              background: "transparent",
              border: 0,
              cursor: "pointer",
              opacity: 0.6,
            }}
            className="hover:opacity-100"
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

  return (
    <section
      style={{
        background: "#fff",
        border: "1px solid #E4E7EF",
        borderRadius: "12px",
        overflow: "hidden",
      }}
    >
      {/* Card header */}
      <div
        style={{
          padding: "16px 20px",
          borderBottom: "1px solid #EEF0F5",
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "12px",
        }}
      >
        <div style={{ minWidth: "220px" }}>
          <div
            style={{
              fontFamily: "var(--font-display)",
              fontSize: "15px",
              fontWeight: 600,
              letterSpacing: "-0.02em",
              color: "#0C1730",
            }}
          >
            Admission requirements &amp; costs
          </div>
          <div
            style={{
              marginTop: "4px",
              fontSize: "12.5px",
              color: "#7D8799",
              textWrap: "pretty",
            }}
          >
            What students need to qualify, and what it costs — shown to students once confirmed.
          </div>
        </div>
        <div
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: "7px",
            fontSize: "12px",
            fontWeight: 600,
            color: unverifiedCount === 0 ? "#0F7A5A" : "#96620A",
            whiteSpace: "nowrap",
          }}
        >
          <span
            style={{
              width: "6px",
              height: "6px",
              borderRadius: "999px",
              background: unverifiedCount === 0 ? "#10B981" : "#F59E0B",
            }}
          />
          {unverifiedCount === 0
            ? "All fields confirmed"
            : `${unverifiedCount} field${unverifiedCount === 1 ? "" : "s"} need your review`}
        </div>
      </div>

      {/* Fields */}
      <div
        style={{
          padding: "20px",
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
          gap: "16px",
        }}
      >
        {NUMERIC_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const borderColor = verified ? "#BFE3D3" : "#EADFC4";
          const bgColor = verified ? "#F6FCF9" : "#FFFDF7";
          const noteColor = verified ? "#0F7A5A" : "#96620A";
          const dotColor = verified ? "#10B981" : "#F59E0B";
          return (
            <div key={field.key} style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
              <label
                style={{
                  fontSize: "10.5px",
                  fontWeight: 600,
                  letterSpacing: "0.08em",
                  textTransform: "uppercase",
                  color: "#7D8799",
                }}
              >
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
                style={{
                  width: "100%",
                  height: "38px",
                  padding: "0 12px",
                  borderRadius: "7px",
                  border: `1px solid ${borderColor}`,
                  background: bgColor,
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  color: "#101B33",
                  outline: "none",
                }}
                className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
              />
              {!touched.has(field.key) && (
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "6px",
                    fontSize: "11px",
                    fontWeight: 500,
                    color: noteColor,
                  }}
                >
                  <span
                    style={{
                      width: "5px",
                      height: "5px",
                      borderRadius: "999px",
                      background: dotColor,
                    }}
                  />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TRI_STATE_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const borderColor = verified ? "#BFE3D3" : "#EADFC4";
          const bgColor = verified ? "#F6FCF9" : "#FFFDF7";
          const noteColor = verified ? "#0F7A5A" : "#96620A";
          const dotColor = verified ? "#10B981" : "#F59E0B";
          return (
            <div key={field.key} style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
              <label
                style={{
                  fontSize: "10.5px",
                  fontWeight: 600,
                  letterSpacing: "0.08em",
                  textTransform: "uppercase",
                  color: "#7D8799",
                }}
              >
                {field.label}
              </label>
              <select
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                style={{
                  width: "100%",
                  height: "38px",
                  padding: "0 10px",
                  borderRadius: "7px",
                  border: `1px solid ${borderColor}`,
                  background: bgColor,
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  color: "#101B33",
                  outline: "none",
                  cursor: "pointer",
                }}
                className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
              >
                <option value="">Not yet verified</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
              {!touched.has(field.key) && (
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "6px",
                    fontSize: "11px",
                    fontWeight: 500,
                    color: noteColor,
                  }}
                >
                  <span
                    style={{
                      width: "5px",
                      height: "5px",
                      borderRadius: "999px",
                      background: dotColor,
                    }}
                  />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {ARRAY_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const borderColor = verified ? "#BFE3D3" : "#EADFC4";
          const bgColor = verified ? "#F6FCF9" : "#FFFDF7";
          const noteColor = verified ? "#0F7A5A" : "#96620A";
          const dotColor = verified ? "#10B981" : "#F59E0B";
          return (
            <div key={field.key} style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
              <label
                style={{
                  fontSize: "10.5px",
                  fontWeight: 600,
                  letterSpacing: "0.08em",
                  textTransform: "uppercase",
                  color: "#7D8799",
                }}
              >
                {field.label}
              </label>
              <input
                type="text"
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified (comma-separated)"
                style={{
                  width: "100%",
                  height: "38px",
                  padding: "0 12px",
                  borderRadius: "7px",
                  border: `1px solid ${borderColor}`,
                  background: bgColor,
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  color: "#101B33",
                  outline: "none",
                }}
                className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
              />
              {!touched.has(field.key) && (
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "6px",
                    fontSize: "11px",
                    fontWeight: 500,
                    color: noteColor,
                  }}
                >
                  <span
                    style={{
                      width: "5px",
                      height: "5px",
                      borderRadius: "999px",
                      background: dotColor,
                    }}
                  />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TEXT_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const borderColor = verified ? "#BFE3D3" : "#EADFC4";
          const bgColor = verified ? "#F6FCF9" : "#FFFDF7";
          const noteColor = verified ? "#0F7A5A" : "#96620A";
          const dotColor = verified ? "#10B981" : "#F59E0B";
          return (
            <div
              key={field.key}
              style={{
                display: "flex",
                flexDirection: "column",
                gap: "6px",
                gridColumn: "1 / -1",
              }}
            >
              <label
                style={{
                  fontSize: "10.5px",
                  fontWeight: 600,
                  letterSpacing: "0.08em",
                  textTransform: "uppercase",
                  color: "#7D8799",
                }}
              >
                {field.label}
              </label>
              <div style={{ maxWidth: "420px" }}>
                <input
                  type="text"
                  value={values[field.key] ?? ""}
                  onChange={(e) => markTouched(field.key, e.target.value)}
                  placeholder="https://university.edu/apply"
                  style={{
                    width: "100%",
                    height: "38px",
                    padding: "0 12px",
                    borderRadius: "7px",
                    border: `1px solid ${borderColor}`,
                    background: bgColor,
                    fontFamily: "var(--font-sans)",
                    fontSize: "13px",
                    color: "#101B33",
                    outline: "none",
                  }}
                  className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
                />
                {!touched.has(field.key) && (
                  <span
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "6px",
                      fontSize: "11px",
                      fontWeight: 500,
                      color: noteColor,
                      marginTop: "6px",
                    }}
                  >
                    <span
                      style={{
                        width: "5px",
                        height: "5px",
                        borderRadius: "999px",
                        background: dotColor,
                      }}
                    />
                    {verified ? "Confirmed by you" : "Not yet verified"}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {formError && (
        <p style={{ padding: "0 20px", fontSize: "13px", color: "#9F1239" }}>{formError}</p>
      )}

      {/* Footer */}
      <div
        style={{
          padding: "14px 20px",
          borderTop: "1px solid #EEF0F5",
          background: "#FBFCFE",
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "14px",
        }}
      >
        <div
          style={{
            flex: "1 1 300px",
            fontSize: "11.5px",
            lineHeight: 1.55,
            color: "#7D8799",
            textWrap: "pretty",
          }}
        >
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
          style={{
            height: "38px",
            padding: "0 16px",
            borderRadius: "7px",
            border: "1px solid transparent",
            background: "#0F2450",
            color: "#fff",
            fontFamily: "var(--font-sans)",
            fontSize: "12.5px",
            fontWeight: 600,
            cursor: "pointer",
            opacity: busy || touched.size === 0 ? 0.45 : 1,
          }}
          className="hover:bg-[#17356E]"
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
  dotColor: string;
  textColor: string;
}[] = [
  { key: "scraped", label: "Live", dotColor: "#10B981", textColor: "#0F7A5A" },
  { key: "staging", label: "Staging (awaiting cutover)", dotColor: "#0D9488", textColor: "#0D9488" },
  { key: "flagged", label: "Flagged (awaiting purge)", dotColor: "#F59E0B", textColor: "#96620A" },
  { key: "superseded", label: "Superseded (awaiting purge)", dotColor: "#C2810B", textColor: "#96620A" },
  { key: "orphaned", label: "Orphaned (no vector)", dotColor: "#E11D48", textColor: "#E11D48" },
  { key: "purge_failed", label: "Purge retry pending", dotColor: "#DB2777", textColor: "#E11D48" },
];

function ChunksCard({ detail }: { detail: UniversityDetail }) {
  const c = detail.chunks;
  const total = c.scraped + c.staging + c.flagged + c.superseded + c.orphaned + c.purge_failed;
  return (
    <section
      style={{
        background: "#fff",
        border: "1px solid #E4E7EF",
        borderRadius: "12px",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "16px 20px",
          borderBottom: "1px solid #EEF0F5",
        }}
      >
        <div
          style={{
            fontFamily: "var(--font-display)",
            fontSize: "15px",
            fontWeight: 600,
            letterSpacing: "-0.02em",
            color: "#0C1730",
          }}
        >
          Processed content
        </div>
        <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799" }}>
          The pieces of text we&apos;ve broken this site into for matching, by state.
        </div>
      </div>
      {total === 0 ? (
        <p style={{ padding: "20px", fontSize: "13px", color: "#6B7688" }}>
          No chunks yet — run a scrape.
        </p>
      ) : (
        <div
          style={{
            padding: "18px 20px",
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))",
            gap: "12px",
          }}
        >
          {CHUNK_TILES.map((tile) => (
            <div
              key={tile.key}
              style={{
                border: "1px solid #E9EDF5",
                borderRadius: "10px",
                padding: "12px 13px",
                background: "#FBFCFE",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "7px" }}>
                <span
                  style={{
                    width: "6px",
                    height: "6px",
                    flex: "0 0 auto",
                    borderRadius: "999px",
                    background: tile.dotColor,
                  }}
                />
                <span style={{ fontSize: "11px", fontWeight: 600, color: "#6B7688", textWrap: "pretty" }}>
                  {tile.label}
                </span>
              </div>
              <div
                style={{
                  marginTop: "7px",
                  fontFamily: "var(--font-display)",
                  fontSize: "20px",
                  fontWeight: 700,
                  letterSpacing: "-0.03em",
                  color: "#0C1730",
                }}
              >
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
      <section
        style={{
          background: "#fff",
          border: "1px solid #E4E7EF",
          borderRadius: "12px",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            padding: "16px 20px",
            borderBottom: "1px solid #EEF0F5",
          }}
        >
          <div
            style={{
              fontFamily: "var(--font-display)",
              fontSize: "15px",
              fontWeight: 600,
              letterSpacing: "-0.02em",
              color: "#0C1730",
            }}
          >
            Fact-check review
          </div>
          <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799" }}>
            Flags raised when something looks off or out of date — pick which value to keep.
          </div>
        </div>
        <div style={{ padding: "22px 20px", display: "flex", alignItems: "center", gap: "9px" }}>
          <span
            style={{
              width: "6px",
              height: "6px",
              borderRadius: "999px",
              background: "#10B981",
            }}
          />
          <span style={{ fontSize: "12.5px", color: "#6B7688" }}>
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      </section>
    );
  }

  return (
    <section
      style={{
        background: "#fff",
        border: "1px solid #E4E7EF",
        borderRadius: "12px",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "16px 20px",
          borderBottom: "1px solid #EEF0F5",
        }}
      >
        <div
          style={{
            fontFamily: "var(--font-display)",
            fontSize: "15px",
            fontWeight: 600,
            letterSpacing: "-0.02em",
            color: "#0C1730",
          }}
        >
          Fact-check review
        </div>
        <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799" }}>
          Flags raised when something looks off or out of date — pick which value to keep.
        </div>
      </div>
      {latestError && (
        <div
          style={{
            margin: "16px 20px 0",
            display: "flex",
            alignItems: "flex-start",
            gap: "10px",
            borderRadius: "10px",
            border: "1px solid rgba(225,29,72,.30)",
            background: "rgba(225,29,72,.10)",
            padding: "12px 14px",
            fontSize: "12px",
            fontWeight: 500,
            color: "#9F1239",
          }}
        >
          <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            We couldn&apos;t check this university for updates last time: {latestError} — re-scrape
            to retry.
          </span>
        </div>
      )}
      {fields.length === 0 ? (
        <div style={{ padding: "22px 20px", display: "flex", alignItems: "center", gap: "9px" }}>
          <span style={{ width: "6px", height: "6px", borderRadius: "999px", background: "#10B981" }} />
          <span style={{ fontSize: "12.5px", color: "#6B7688" }}>
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column" }}>
          {fields.map((field, i) => {
            const isNew = field.current === null;
            const isEditing = editingId === field.id;
            return (
              <div
                key={field.id}
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  gap: "16px",
                  padding: "14px 20px",
                  borderTop: i > 0 ? "1px solid rgba(228,231,239,.40)" : "none",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <span
                    style={{
                      width: "6px",
                      height: "6px",
                      borderRadius: "999px",
                      background: isNew ? "#0D9488" : "#F59E0B",
                    }}
                  />
                  <span
                    style={{
                      fontFamily: "var(--font-mono)",
                      fontSize: "12px",
                      fontWeight: 600,
                      color: "rgba(16,27,51,0.85)",
                    }}
                  >
                    {field.field_name}
                  </span>
                </div>
                <div
                  style={{
                    display: "flex",
                    flex: 1,
                    alignItems: "center",
                    gap: "10px",
                    fontSize: "13px",
                    color: "#6B7688",
                  }}
                >
                  <span>{field.current === null ? "—" : String(field.current)}</span>
                  <span style={{ color: "rgba(107,118,136,.40)" }}>→</span>
                  {isEditing ? (
                    <input
                      autoFocus
                      value={editValue}
                      aria-label={`edited value for ${field.field_name}`}
                      onChange={(e) => setEditValue(e.target.value)}
                      style={{
                        width: "128px",
                        height: "32px",
                        borderRadius: "7px",
                        border: "1px solid #17356E",
                        background: "#fff",
                        padding: "0 10px",
                        fontSize: "13px",
                        color: "#101B33",
                        outline: "none",
                      }}
                    />
                  ) : (
                    <span
                      style={{
                        borderRadius: "7px",
                        background: "rgba(15, 36, 80,.10)",
                        padding: "4px 10px",
                        fontSize: "13px",
                        fontWeight: 600,
                        color: "#0f2450",
                      }}
                    >
                      {String(field.proposed)}
                    </span>
                  )}
                </div>
                <div style={{ marginLeft: "auto", display: "flex", flexWrap: "wrap", gap: "6px" }}>
                  {isEditing ? (
                    <>
                      <SmallButton
                        label="Save"
                        onClick={() => resolve(field.id, "edit", editValue)}
                        disabled={busy}
                        style={{
                          background: "#0F2450",
                          color: "#fff",
                          border: "1px solid transparent",
                        }}
                      />
                      <SmallButton
                        label="Cancel"
                        onClick={() => setEditingId(null)}
                        style={{
                          background: "transparent",
                          color: "#6B7688",
                          border: "1px solid #E4E7EF",
                        }}
                      />
                    </>
                  ) : (
                    <>
                      <SmallButton
                        label="Keep current"
                        onClick={() => resolve(field.id, "keep")}
                        disabled={busy}
                        style={{
                          background: "transparent",
                          color: "#6B7688",
                          border: "1px solid #E4E7EF",
                        }}
                      />
                      <SmallButton
                        label="Accept"
                        onClick={() => resolve(field.id, "accept")}
                        disabled={busy}
                        style={{
                          background: "#0f2450",
                          color: "#fff",
                          border: "1px solid transparent",
                        }}
                      />
                      <SmallButton
                        label="Edit"
                        icon={<IconEdit className="h-3 w-3" />}
                        onClick={() => {
                          setEditValue(String(field.proposed));
                          setEditingId(field.id);
                        }}
                        disabled={busy}
                        style={{
                          background: "transparent",
                          color: "#17356E",
                          border: "1px solid rgba(23,53,110,.40)",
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

function SmallButton({
  label,
  icon,
  onClick,
  disabled,
  style,
}: {
  label: string;
  icon?: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  style?: React.CSSProperties;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "4px",
        height: "28px",
        padding: "0 10px",
        borderRadius: "6px",
        fontSize: "11.5px",
        fontWeight: 600,
        fontFamily: "var(--font-sans)",
        cursor: "pointer",
        opacity: disabled ? 0.5 : 1,
        ...style,
      }}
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
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "5px",
        fontSize: "11px",
        fontWeight: 600,
        whiteSpace: "nowrap",
        borderRadius: "999px",
        padding: "3px 9px",
        color: active ? "#0F7A5A" : "#E11D48",
        background: active ? "rgba(16,185,129,.10)" : "rgba(225,29,72,.06)",
      }}
    >
      <span
        style={{
          width: "5px",
          height: "5px",
          borderRadius: "999px",
          background: active ? "#10B981" : "#E11D48",
        }}
      />
      {active ? "Active" : status.charAt(0).toUpperCase() + status.slice(1)}
    </span>
  );
}

function Tag({ tone = "amber", children }: { tone?: "amber" | "brand"; children: React.ReactNode }) {
  return (
    <span
      style={{
        alignSelf: "flex-start",
        whiteSpace: "nowrap",
        borderRadius: "999px",
        padding: "2px 8px",
        fontSize: "10.5px",
        fontWeight: 600,
        fontFamily: "var(--font-mono)",
        color: tone === "brand" ? "#0D9488" : "#96620A",
        background: tone === "brand" ? "rgba(13,148,136,.10)" : "rgba(245,158,11,.13)",
      }}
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
    <section
      style={{
        background: "#fff",
        border: "1px solid #E4E7EF",
        borderRadius: "12px",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "16px 20px",
          borderBottom: "1px solid #EEF0F5",
        }}
      >
        <div
          style={{
            fontFamily: "var(--font-display)",
            fontSize: "15px",
            fontWeight: 600,
            letterSpacing: "-0.02em",
            color: "#0C1730",
          }}
        >
          Approved web pages
        </div>
        <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799" }}>
          Pages we&apos;re allowed to read from for this university.
        </div>
      </div>
      {whitelist.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column" }}>
          {whitelist.map((row, i) => (
            <div
              key={row.id}
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: "12px",
                padding: "12px 20px",
                borderBottom: i < whitelist.length - 1 ? "1px solid #F2F4F8" : "none",
              }}
            >
              {row.status === "active" && (
                <input
                  type="checkbox"
                  aria-label={`select ${row.url} for scrape`}
                  checked={selected.has(row.id)}
                  onChange={() => onToggle(row.id)}
                  style={{
                    width: "15px",
                    height: "15px",
                    flexShrink: 0,
                    accentColor: "#17356E",
                    cursor: "pointer",
                  }}
                />
              )}
              <span
                style={{
                  flex: "1 1 260px",
                  minWidth: 0,
                  fontFamily: "var(--font-mono)",
                  fontSize: "11.5px",
                  color: "#2563C9",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                {row.url}
              </span>
              {row.last_scrape_error && (
                <span
                  style={{
                    fontSize: "11px",
                    color: "#9F1239",
                  }}
                >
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
                  style={{
                    background: "#fff",
                    color: "#E11D48",
                    border: "1px solid #F3C7CE",
                  }}
                />
              ) : (
                <SmallButton
                  label="Restore"
                  onClick={() => run("Restore link", () => api.restoreUrl(id, row.id))}
                  disabled={busy}
                  style={{
                    background: "transparent",
                    color: "#6B7688",
                    border: "1px solid #E4E7EF",
                  }}
                />
              )}
            </div>
          ))}
        </div>
      )}
      <div
        style={{
          padding: "18px 20px",
          background: "#FBFCFE",
          borderTop: "1px solid #EEF0F5",
        }}
      >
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
      <div style={{ fontSize: "13px", fontWeight: 600, color: "#0C1730" }}>Find more pages</div>
      <div style={{ marginTop: "3px", marginBottom: "12px", fontSize: "12px", color: "#7D8799" }}>
        Give us a starting address and we&apos;ll suggest more pages from the same site.
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", marginBottom: "10px" }}>
        <input
          value={siteUrl}
          onChange={(e) => setSiteUrl(e.target.value)}
          placeholder="https://university.ac.uk"
          style={{
            flex: "1 1 240px",
            minWidth: "180px",
            height: "38px",
            padding: "0 12px",
            borderRadius: "7px",
            border: "1px solid #E4E7EF",
            background: "#fff",
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "#101B33",
            outline: "none",
          }}
          className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
        />
        <input
          value={keywords}
          onChange={(e) => setKeywords(e.target.value)}
          placeholder="keywords, comma-separated (max 5)"
          style={{
            flex: "1 1 220px",
            minWidth: "180px",
            height: "38px",
            padding: "0 12px",
            borderRadius: "7px",
            border: "1px solid #E4E7EF",
            background: "#fff",
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "#101B33",
            outline: "none",
          }}
          className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
        />
        <button
          type="button"
          onClick={() => void discover()}
          disabled={discovering || siteUrl.trim() === ""}
          style={{
            height: "38px",
            padding: "0 16px",
            borderRadius: "7px",
            border: 0,
            background: "#0F2450",
            color: "#fff",
            fontFamily: "var(--font-sans)",
            fontSize: "12.5px",
            fontWeight: 600,
            cursor: "pointer",
            opacity: discovering || siteUrl.trim() === "" ? 0.5 : 1,
          }}
          className="hover:brightness-110"
        >
          {discovering ? "Discovering…" : "Discover"}
        </button>
      </div>
      {discoverError && (
        <p style={{ fontSize: "12px", fontWeight: 500, color: "#9F1239", marginBottom: "10px" }}>
          {discoverError}
        </p>
      )}
      {stale.length > 0 && (
        <div
          style={{
            borderRadius: "10px",
            border: "1px solid rgba(225,29,72,.30)",
            background: "rgba(225,29,72,.10)",
            padding: "14px",
            marginBottom: "10px",
          }}
        >
          <div style={{ fontSize: "12px", fontWeight: 700, color: "#9F1239", marginBottom: "10px" }}>
            Stale whitelisted links — direct probe confirmed they are gone
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
            {stale.map((link) => (
              <div
                key={link.id}
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  gap: "10px",
                  fontSize: "12px",
                }}
              >
                <span
                  style={{
                    whiteSpace: "nowrap",
                    borderRadius: "999px",
                    padding: "2px 8px",
                    fontSize: "10.5px",
                    fontWeight: 600,
                    color: "#E11D48",
                    background: "rgba(225,29,72,.12)",
                  }}
                >
                  {link.reason}
                </span>
                <span
                  style={{
                    fontFamily: "var(--font-mono)",
                    fontSize: "11px",
                    color: "#6B7688",
                    wordBreak: "break-all",
                  }}
                >
                  {link.url}
                </span>
                <div style={{ marginLeft: "auto" }}>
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
                    style={{
                      background: "#fff",
                      color: "#E11D48",
                      border: "1px solid #F3C7CE",
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {candidates && (
        <>
          <div
            style={{
              border: "1px solid #E9EDF5",
              borderRadius: "10px",
              background: "#fff",
              maxHeight: "230px",
              overflowY: "auto",
              marginBottom: "10px",
            }}
          >
            {candidates.map((link) => (
              <label
                key={link.normalized_url}
                style={{
                  display: "flex",
                  alignItems: "flex-start",
                  gap: "11px",
                  padding: "11px 13px",
                  borderBottom: "1px solid #F2F4F8",
                  cursor: "pointer",
                }}
                className="hover:bg-[#F8FAFD]"
              >
                <input
                  type="checkbox"
                  checked={selected.has(link.url)}
                  disabled={link.already_whitelisted}
                  onChange={() => toggle(link.url)}
                  style={{
                    marginTop: "2px",
                    width: "15px",
                    height: "15px",
                    accentColor: "#17356E",
                    cursor: "pointer",
                  }}
                />
                <span style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: "5px" }}>
                  <span
                    style={{
                      fontFamily: "var(--font-mono)",
                      fontSize: "11.5px",
                      color: "#4A5567",
                      wordBreak: "break-all",
                    }}
                  >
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
            style={{
              height: "34px",
              padding: "0 14px",
              borderRadius: "7px",
              border: 0,
              background: selected.size > 0 ? "#0F2450" : "#EEF0F5",
              color: selected.size > 0 ? "#fff" : "#A7AEBC",
              fontFamily: "var(--font-sans)",
              fontSize: "12.5px",
              fontWeight: 600,
              cursor: "pointer",
              opacity: busy ? 0.5 : 1,
            }}
            className="hover:brightness-110"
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
    <div
      style={{
        borderRadius: "10px",
        border: "1px solid #E9EDF5",
        background: "#FBFCFE",
        overflow: "hidden",
      }}
    >
      <div
        style={{
          padding: "12px 14px",
          borderBottom: "1px solid #EEF0F5",
          fontSize: "12px",
          color: "#7D8799",
        }}
      >
        Heading-split candidates — pick the ones worth scraping.
      </div>
      <div style={{ maxHeight: "240px", overflowY: "auto" }}>
        {reviewError && (
          <p style={{ padding: "10px 14px", fontSize: "12px", color: "#9F1239" }}>{reviewError}</p>
        )}
        {candidates && candidates.length === 0 && (
          <p style={{ padding: "10px 14px", fontSize: "12px", color: "#6B7688" }}>
            No sections found in this PDF.
          </p>
        )}
        {candidates &&
          candidates.map((section) => (
            <label
              key={section.section_index}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "11px",
                padding: "11px 14px",
                borderBottom: "1px solid #F2F4F8",
                cursor: "pointer",
              }}
              className="hover:bg-[#F4F7FC]"
            >
              <input
                type="checkbox"
                aria-label={`select section ${section.section_index}`}
                checked={chosen.has(section.section_index)}
                disabled={section.already_selected}
                onChange={() => toggle(section.section_index)}
                style={{
                  width: "15px",
                  height: "15px",
                  accentColor: "#17356E",
                  cursor: "pointer",
                }}
              />
              <span style={{ flex: 1, minWidth: 0, fontSize: "12.5px", color: "#101B33", textWrap: "pretty" }}>
                {section.heading ?? <em style={{ color: "#6B7688" }}>preamble</em>}
              </span>
              <span
                style={{
                  fontFamily: "var(--font-mono)",
                  fontSize: "11px",
                  color: "#9AA3B2",
                  whiteSpace: "nowrap",
                }}
              >
                {section.char_count.toLocaleString()} chars
              </span>
              {section.suggested_data_type && <Tag>{section.suggested_data_type}</Tag>}
              {section.already_selected && <Tag tone="brand">selected</Tag>}
            </label>
          ))}
      </div>
      <div style={{ padding: "12px 14px" }}>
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
          style={{
            height: "34px",
            padding: "0 14px",
            borderRadius: "7px",
            border: 0,
            background: chosen.size > 0 ? "#0F2450" : "#EEF0F5",
            color: chosen.size > 0 ? "#fff" : "#A7AEBC",
            fontFamily: "var(--font-sans)",
            fontSize: "12.5px",
            fontWeight: 600,
            cursor: "pointer",
            opacity: busy || loading ? 0.5 : 1,
          }}
          className="hover:brightness-110"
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
        style={{ display: "none" }}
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
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: "6px",
          height: "38px",
          padding: "0 14px",
          borderRadius: "7px",
          border: "1px solid #E4E7EF",
          background: "#fff",
          color: "#17356E",
          fontFamily: "var(--font-sans)",
          fontSize: "12.5px",
          fontWeight: 600,
          cursor: "pointer",
          opacity: busy ? 0.5 : 1,
        }}
        className="hover:bg-[#EEF2FB] hover:border-[#B9C7E6]"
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
    <section
      style={{
        background: "#fff",
        border: "1px solid #E4E7EF",
        borderRadius: "12px",
        overflow: "hidden",
      }}
    >
      {/* Card header */}
      <div
        style={{
          padding: "16px 20px",
          borderBottom: "1px solid #EEF0F5",
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "12px",
        }}
      >
        <div style={{ minWidth: "200px" }}>
          <div
            style={{
              fontFamily: "var(--font-display)",
              fontSize: "15px",
              fontWeight: 600,
              letterSpacing: "-0.02em",
              color: "#0C1730",
            }}
          >
            Uploaded documents
          </div>
          <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799" }}>
            Brochures and fee schedules we&apos;ve read for facts.
          </div>
        </div>
        <div style={{ marginLeft: "auto" }}>
          <UploadPdfControl id={id} busy={busy} run={run} />
        </div>
      </div>

      {pdfs.length === 0 ? (
        <p style={{ padding: "20px", fontSize: "13px", color: "#6B7688" }}>No PDFs uploaded.</p>
      ) : (
        pdfs.map((pdf, pi) => (
          <div key={pdf.pdf_id} style={{ borderBottom: pi < pdfs.length - 1 ? "1px solid #EEF0F5" : "none" }}>
            {/* PDF info bar */}
            <div
              style={{
                padding: "16px 20px",
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: "12px",
                borderBottom: "1px solid #EEF0F5",
              }}
            >
              <div style={{ flex: "1 1 240px", minWidth: 0 }}>
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "9px" }}>
                  <span style={{ fontSize: "13px", fontWeight: 600, color: "#0C1730" }}>
                    {pdf.original_filename}
                  </span>
                  <span
                    style={{
                      fontFamily: "var(--font-mono)",
                      fontSize: "11px",
                      color: "#9AA3B2",
                    }}
                  >
                    {pdf.pdf_id}
                  </span>
                </div>
                <div style={{ marginTop: "4px", fontSize: "11.5px", color: "#8A93A3" }}>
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
                  style={{
                    background: "#FFFDF7",
                    color: "#96620A",
                    border: "1px solid #EADFC4",
                  }}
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
                  style={{
                    background: "#fff",
                    color: "#E11D48",
                    border: "1px solid #F3C7CE",
                  }}
                />
              ) : (
                <SmallButton
                  label="Restore"
                  onClick={() => run("Restore PDF", () => api.restorePdf(id, pdf.pdf_id))}
                  disabled={busy}
                  style={{
                    background: "transparent",
                    color: "#6B7688",
                    border: "1px solid #E4E7EF",
                  }}
                />
              )}
            </div>

            {/* Section review panel */}
            {pdf.status === "active" && reviewOpenPdfId === pdf.pdf_id && (
              <div style={{ padding: "0 20px 16px" }}>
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
              <div style={{ display: "flex", flexDirection: "column" }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: "12px",
                    padding: "10px 20px",
                    background: "#FBFCFE",
                    borderBottom: "1px solid #EEF0F5",
                  }}
                >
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
                  <span style={{ width: "20px" }} />
                  <span
                    style={{
                      width: "26px",
                      fontSize: "10.5px",
                      fontWeight: 600,
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                      color: "#9AA3B2",
                    }}
                  >
                    #
                  </span>
                  <span
                    style={{
                      flex: 1,
                      fontSize: "10.5px",
                      fontWeight: 600,
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                      color: "#9AA3B2",
                    }}
                  >
                    Heading
                  </span>
                  <span
                    style={{
                      width: "90px",
                      fontSize: "10.5px",
                      fontWeight: 600,
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                      color: "#9AA3B2",
                    }}
                  >
                    Type
                  </span>
                  <span
                    style={{
                      width: "72px",
                      fontSize: "10.5px",
                      fontWeight: 600,
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                      color: "#9AA3B2",
                    }}
                  >
                    Status
                  </span>
                  <span
                    style={{
                      width: "76px",
                      textAlign: "right",
                      fontSize: "10.5px",
                      fontWeight: 600,
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                      color: "#9AA3B2",
                    }}
                  >
                    Actions
                  </span>
                </div>
                {pdf.sections.map((section, si) => (
                  <div
                    key={section.id}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "12px",
                      padding: "12px 20px",
                      borderBottom: si < pdf.sections.length - 1 ? "1px solid #F2F4F8" : "none",
                    }}
                    className="hover:bg-[#FBFCFE]"
                  >
                    <span style={{ width: "20px", display: "flex", alignItems: "center" }}>
                      {section.status === "active" && pdf.status === "active" && (
                        <input
                          type="checkbox"
                          aria-label={`select section ${section.section_index} for scrape`}
                          checked={selected.has(section.id)}
                          onChange={() => onToggle(section.id)}
                          style={{ width: "15px", height: "15px", accentColor: "#17356E", cursor: "pointer" }}
                        />
                      )}
                    </span>
                    <span
                      style={{
                        width: "26px",
                        fontFamily: "var(--font-mono)",
                        fontSize: "11.5px",
                        color: "#9AA3B2",
                      }}
                    >
                      {section.section_index}
                    </span>
                    <span
                      style={{
                        flex: 1,
                        minWidth: 0,
                        fontSize: "12.5px",
                        color: "#101B33",
                        textWrap: "pretty",
                      }}
                    >
                      {section.heading ?? <em style={{ color: "#6B7688" }}>preamble</em>}
                    </span>
                    <span style={{ width: "90px" }}>
                      {section.data_type ? (
                        <Tag>{section.data_type}</Tag>
                      ) : (
                        <span style={{ fontSize: "11px", color: "#9AA3B2" }}>untagged</span>
                      )}
                    </span>
                    <span style={{ width: "72px" }}>
                      <StatusPill status={section.status} />
                    </span>
                    <span style={{ width: "76px", display: "flex", justifyContent: "flex-end" }}>
                      {section.status === "active" ? (
                        <SmallButton
                          label="Remove"
                          onClick={() =>
                            run("Remove section", () => api.removeSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          style={{
                            background: "#fff",
                            color: "#E11D48",
                            border: "1px solid #F3C7CE",
                          }}
                        />
                      ) : (
                        <SmallButton
                          label="Restore"
                          onClick={() =>
                            run("Restore section", () => api.restoreSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          style={{
                            background: "transparent",
                            color: "#6B7688",
                            border: "1px solid #E4E7EF",
                          }}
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
