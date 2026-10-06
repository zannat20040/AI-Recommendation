"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type ScrapeSelection, type UniversityDetail } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import {
  CUTOVER_MAX_POLL_ATTEMPTS,
  PURGE_MAX_POLL_ATTEMPTS,
  SCRAPE_MAX_POLL_ATTEMPTS,
  formatElapsed,
  pollTaskUntilTerminal,
  type PollOutcome,
} from "@/lib/pollTask";
import {
  formatCutoverResult,
  formatPurgeResult,
  formatScrapeResult,
  type ResultTier,
} from "@/lib/taskReports";
import {
  IconActivity,
  IconArrowLeft,
  IconCheck,
  IconCleanUp,
  IconEdit,
  IconPublish,
  IconRefresh,
  IconTrash,
  IconX,
} from "@/components/icons";
import { useBreadcrumb } from "@/components/TopBar";
import { RequirementsCard } from "@/components/universities/RequirementsCard";
import { ChunksCard } from "@/components/universities/ChunksCard";
import { DeltaCard } from "@/components/universities/DeltaCard";
import { LinksCard } from "@/components/universities/LinksCard";
import { PdfsCard } from "@/components/universities/PdfsCard";
import { SmallButton } from "@/components/universities/SmallButton";
import { UniversityDetailSkeleton } from "@/components/skeletons/Skeleton";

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

function reportPollOutcome(
  outcome: Exclude<PollOutcome, { kind: "aborted" }>,
  label: string,
  format: (result: unknown) => { tier: ResultTier; message: string },
  pendingDetail: string,
  setBanner: (b: { type: ResultTier; title: string; detail?: string }) => void,
) {
  if (outcome.kind === "success") {
    const { tier, message } = format(outcome.result);
    setBanner({ type: tier, title: label, detail: message });
  } else if (outcome.kind === "failure") {
    setBanner({ type: "error", title: `${label} failed`, detail: outcome.error });
  } else {
    setBanner({ type: "pending", title: label, detail: pendingDetail });
  }
}

// Literal per-type accent lookup for the banner below -- mirrors hashAccent/
// initialsOf above: plain functions, not inline logic embedded in JSX.
function bannerAccent(type: ResultTier) {
  if (type === "success") {
    return { border: "border-brand/30", bg: "bg-brand/10", iconBg: "bg-brand/25", iconColor: "text-brand-tint", textColor: "text-brand-tint" };
  }
  if (type === "pending") {
    return { border: "border-health-amber/30", bg: "bg-health-amber/10", iconBg: "bg-health-amber/25", iconColor: "text-health-amber", textColor: "text-status-amber" };
  }
  return { border: "border-status-red/30", bg: "bg-status-red/10", iconBg: "bg-status-red/25", iconColor: "text-status-red-tint", textColor: "text-status-red-tint" };
}

function LoadingState() {
  return <UniversityDetailSkeleton />;
}

// A single selected source for the sequential-scrape queue below.
type QueueItem = { kind: "url"; id: number; label: string } | { kind: "pdf"; id: string; label: string };

export default function UniversityDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const router = useRouter();
  const [detail, setDetail] = useState<UniversityDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<
    { type: ResultTier; title: string; detail?: string } | null
  >(null);
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState<"scrape" | "cutover" | "purge" | null>(null);
  const [gone, setGone] = useState(false);
  const [selectedUrlIds, setSelectedUrlIds] = useState<Set<number>>(new Set());
  const [selectedPdfIds, setSelectedPdfIds] = useState<Set<string>>(new Set());
  const selectedCount = selectedUrlIds.size + selectedPdfIds.size;
  const [renaming, setRenaming] = useState(false);
  const [nameDraft, setNameDraft] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const { setCrumb } = useBreadcrumb();

  // Sequential-scrape queue (2026-10, real request: scraping several
  // sources in one combined call forced the delta-check LLM to extract one
  // scalar value from ALL of them concatenated together -- e.g. two PDFs
  // with different IELTS requirements produced one blended/averaged-looking
  // number instead of either real value. Scraping sources one at a time
  // sidesteps this entirely (each delta-check call only ever sees that one
  // source's content), so a multi-select scrape now runs each selection
  // through its own real scrape, pausing after each one until its own
  // Fact-check review (DeltaCard) is fully resolved before moving to the
  // next -- see docs/roadmap.md §9 for the full writeup.
  const [scrapeQueue, setScrapeQueue] = useState<{
    items: QueueItem[];
    index: number;
    total: number;
  } | null>(null);
  const queueActive = scrapeQueue !== null;
  const cancelQueueRef = useRef(false);

  useEffect(() => {
    // Created HERE, not at useRef-init time: React Strict Mode's dev-only
    // mount -> cleanup -> mount double-invoke would otherwise abort this
    // exact controller during the simulated cleanup and never replace it,
    // permanently poisoning every later poll for the rest of this page
    // instance's life (pollTaskUntilTerminal's first check would see
    // signal.aborted === true immediately and silently bail out of
    // runTask with no banner shown, even though the real scrape/cutover
    // task keeps running server-side). Creating a fresh controller on
    // each real effect run means Strict Mode's extra cycle gets its own
    // instance, aborted and discarded, while the surviving mount gets one
    // that's never been touched.
    const controller = new AbortController();
    abortRef.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (detail) {
      setCrumb(detail.metadata.university_name);
    }
  }, [detail, setCrumb]);

  function toggleIn<T>(set: Set<T>, val: T): Set<T> {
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

  function openRename() {
    setNameDraft(detail?.metadata.university_name ?? "");
    setRenaming(true);
  }

  async function handleRename() {
    const name = nameDraft.trim();
    if (!name || name === detail?.metadata.university_name) {
      setRenaming(false);
      return;
    }
    setRenameBusy(true);
    try {
      await api.renameUniversity(id, name);
      setRenaming(false);
      await refresh();
    } catch (exc) {
      setBanner({
        type: "error",
        title: "Couldn't rename this university",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      setRenameBusy(false);
    }
  }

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
    actionKind: "scrape" | "cutover" | "purge",
    enqueue: () => Promise<{ task_id: string }>,
    maxAttempts: number,
    format: (result: unknown) => { tier: ResultTier; message: string },
  ) {
    setBusy(true);
    setBusyAction(actionKind);
    setBanner(null);
    try {
      const { task_id } = await enqueue();
      const outcome = await pollTaskUntilTerminal(task_id, maxAttempts, abortRef.current?.signal);
      if (outcome.kind === "aborted") return;
      reportPollOutcome(
        outcome,
        label,
        format,
        "This is taking longer than expected — it may still finish in the background.",
        setBanner,
      );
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
          const outcome = await pollTaskUntilTerminal(exc.taskId, maxAttempts, abortRef.current?.signal);
          if (outcome.kind === "aborted") return;
          reportPollOutcome(
            outcome,
            label,
            format,
            `The in-flight ${actionKind} is taking longer than expected — it may still finish in the background.`,
            setBanner,
          );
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

  // Waits until this university has no pending Fact-check fields left, i.e.
  // the admin has resolved everything the current queue item's scrape
  // proposed. Fetches fresh from the backend on every check (not just reads
  // from `detail` state) -- resolving a field already refreshes `detail`
  // via DeltaCard's own `run` call, but a plain state read here would race
  // against React's own render/effect timing with no guarantee the very
  // first check sees that update, so this polls the real source of truth
  // directly instead. `busy` is deliberately left false while this runs so
  // DeltaCard's Keep/Accept/Edit buttons stay interactive during the pause.
  async function waitForDeltaFieldsResolved() {
    while (true) {
      if (cancelQueueRef.current || abortRef.current?.signal.aborted) return;
      try {
        const d = await api.getUniversity(id);
        setDetail(d);
        if (d.pending_delta_fields.length === 0) return;
      } catch (exc) {
        console.error("checking for pending review fields failed, retrying:", exc);
      }
      if (cancelQueueRef.current || abortRef.current?.signal.aborted) return;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }

  async function scrapeOneQueueItem(item: QueueItem): Promise<void> {
    setBusy(true);
    setBusyAction("scrape");
    setBanner(null);
    try {
      const selection: ScrapeSelection =
        item.kind === "url" ? { url_ids: [item.id] } : { pdf_ids: [item.id] };
      const { task_id } = await api.scrape(id, selection);
      const outcome = await pollTaskUntilTerminal(task_id, SCRAPE_MAX_POLL_ATTEMPTS, abortRef.current?.signal);
      if (outcome.kind === "aborted") return;
      reportPollOutcome(
        outcome,
        `Scraping "${item.label}"`,
        formatScrapeResult,
        "This is taking longer than expected — it may still finish in the background.",
        setBanner,
      );
      await refresh();
    } catch (exc) {
      // A 409 (another scrape/cutover/purge already running) or any other
      // failure here just skips this one source -- same resilience as the
      // bulk course-entry loops (course-entries/[universityId]/page.tsx),
      // one bad item shouldn't abort the whole queue.
      console.error(`Scraping "${item.label}" failed:`, exc);
      setBanner({
        type: "error",
        title: `Scraping "${item.label}" failed`,
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      setBusy(false);
      setBusyAction(null);
    }
  }

  // The real fix for "scraping several at once gives averaged-looking
  // review values": each selected source gets its OWN scrape + its OWN
  // Fact-check review, one at a time, instead of one combined scrape whose
  // delta-check call saw every source's content concatenated together.
  async function runSequentialScrape(items: QueueItem[]) {
    if (items.length === 0) return;
    cancelQueueRef.current = false;
    setScrapeQueue({ items, index: 0, total: items.length });
    for (let i = 0; i < items.length; i++) {
      if (cancelQueueRef.current || abortRef.current?.signal.aborted) break;
      setScrapeQueue({ items, index: i, total: items.length });
      await scrapeOneQueueItem(items[i]);
      if (cancelQueueRef.current || abortRef.current?.signal.aborted) break;
      await waitForDeltaFieldsResolved();
    }
    setScrapeQueue(null);
    if (!cancelQueueRef.current) {
      setBanner({
        type: "success",
        title: "Sequential scrape complete",
        detail: `Reviewed ${items.length} source${items.length === 1 ? "" : "s"}, one at a time.`,
      });
    }
  }

  function cancelSequentialScrape() {
    cancelQueueRef.current = true;
    setScrapeQueue(null);
  }

  const accent = hashAccent(id);
  const bannerStyle = banner ? bannerAccent(banner.type) : null;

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
            className="inline-flex items-center gap-1.5 rounded-md bg-[#0F2450] px-5 py-3 text-sm font-semibold text-white hover:bg-[#17356E]"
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
              {renaming ? (
                <div className="flex items-center gap-1.5">
                  <input
                    autoFocus
                    value={nameDraft}
                    onChange={(e) => setNameDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void handleRename();
                      if (e.key === "Escape") setRenaming(false);
                    }}
                    disabled={renameBusy}
                    maxLength={255}
                    className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-surface px-3 font-display text-[18px] font-bold text-ink-strong outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
                  />
                  <button
                    type="button"
                    onClick={() => void handleRename()}
                    disabled={renameBusy}
                    aria-label="Save name"
                    className="flex h-8 w-8 flex-none items-center justify-center rounded-lg text-status-green hover:bg-status-green-bg disabled:opacity-50"
                  >
                    <IconCheck className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setRenaming(false)}
                    disabled={renameBusy}
                    aria-label="Cancel rename"
                    className="flex h-8 w-8 flex-none items-center justify-center rounded-lg text-ink-muted hover:bg-hover-subtle disabled:opacity-50"
                  >
                    <IconX className="h-4 w-4" />
                  </button>
                </div>
              ) : (
                <div className="flex items-center gap-1.5">
                  <h1 className="m-0 font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
                    {detail.metadata.university_name}
                  </h1>
                  <button
                    type="button"
                    onClick={openRename}
                    aria-label="Rename university"
                    title="Rename (name only, no merging of duplicate university rows)"
                    className="flex h-7 w-7 flex-none items-center justify-center rounded-lg text-ink-subtle hover:bg-hover-subtle hover:text-ink-nav"
                  >
                    <IconEdit className="h-3.5 w-3.5" />
                  </button>
                </div>
              )}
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
               
              </div>
            </div>
          </div>

          {/* Action buttons */}
          <div className="flex flex-wrap gap-2">
            {selectedCount > 0 && (
              <button
                type="button"
                disabled={busy || queueActive}
                onClick={() => {
                  const items: QueueItem[] = [
                    ...[...selectedUrlIds].map(
                      (urlId): QueueItem => ({
                        kind: "url",
                        id: urlId,
                        label: detail.whitelist.find((w) => w.id === urlId)?.url ?? `url #${urlId}`,
                      }),
                    ),
                    ...[...selectedPdfIds].map(
                      (pdfId): QueueItem => ({
                        kind: "pdf",
                        id: pdfId,
                        label: detail.pdfs.find((p) => p.pdf_id === pdfId)?.original_filename ?? pdfId,
                      }),
                    ),
                  ];
                  setSelectedUrlIds(new Set());
                  setSelectedPdfIds(new Set());
                  void runSequentialScrape(items);
                }}
                className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-primary-border bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
              >
                {busyAction === "scrape" ? (
                  <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
                ) : (
                  <IconRefresh className="h-3.5 w-3.5" />
                )}
                Scrape selected one by one ({selectedCount})
              </button>
            )}
            <button
              type="button"
              disabled={busy || queueActive}
              onClick={() => {
                // Same real bug as "Scrape selected" (§9.35) -- a no-selection
                // scrape re-scrapes EVERY active source, and used to combine
                // all of their content into one delta-check call too, so this
                // goes through the exact same one-source-at-a-time queue
                // rather than its own separate combined call.
                const items: QueueItem[] = [
                  ...detail.whitelist
                    .filter((w) => w.status === "active")
                    .map((w): QueueItem => ({ kind: "url", id: w.id, label: w.url })),
                  ...detail.pdfs
                    .filter((p) => p.status === "active")
                    .map((p): QueueItem => ({ kind: "pdf", id: p.pdf_id, label: p.original_filename })),
                ];
                void runSequentialScrape(items);
              }}
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-primary-border bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
            >
              {busyAction === "scrape" ? (
                <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
              ) : (
                <IconRefresh className="h-3.5 w-3.5" />
              )}
              Get latest data
            </button>
            <Link
              href={`/scrape-activity/${id}`}
              className="inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-line bg-white text-ink-muted font-sans text-[12.5px] font-semibold no-underline cursor-pointer hover:bg-hover-subtle"
            >
              <IconActivity className="h-3.5 w-3.5" />
              Scrape activity
            </Link>
            <button
              type="button"
              disabled={busy || queueActive}
              onClick={() =>
                runTask("Publish updates", "cutover", () => api.cutover(id), CUTOVER_MAX_POLL_ATTEMPTS, formatCutoverResult)
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-transparent bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#17356E] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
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
                disabled={busy || queueActive}
                onClick={() =>
                  confirmAction({
                    description: `Remove the imported Excel data for ${detail.metadata.university_name}? Its excel-sourced content will be flagged for removal (permanently deleted on the next Clean up) — real scraped content added since then is not affected.`,
                    confirmLabel: "Remove Excel data",
                    onConfirm: () => run("Remove Excel data", () => api.removeExcelData(id)),
                  })
                }
                className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-[#F2D08A] bg-health-amber/12 text-status-amber font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
              >
                <IconCleanUp className="h-3.5 w-3.5" />
                Remove Excel data
              </button>
            )}
            <button
              type="button"
              disabled={busy || queueActive}
              onClick={() =>
                confirmAction({
                  description: `Clean up old content for ${detail.metadata.university_name}? Content that's already been replaced or removed will be permanently deleted. This can't be undone.`,
                  confirmLabel: "Clean up",
                  onConfirm: () =>
                    runTask(
                      "Clean up",
                      "purge",
                      () => api.purge(id),
                      PURGE_MAX_POLL_ATTEMPTS,
                      formatPurgeResult,
                    ),
                })
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
                flaggedCount > 0 ? "border-[#F2D08A] bg-health-amber/12 text-status-amber" : "border-line bg-white text-ink-nav"
              } ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
            >
              {busyAction === "purge" ? (
                <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
              ) : (
                <IconCleanUp className="h-3.5 w-3.5" />
              )}
              Clean up
            </button>
            <button
              type="button"
              disabled={busy || queueActive}
              onClick={() =>
                confirmAction({
                  title: "Run the pipeline agent?",
                  description: `This will autonomously sync from the CRM, research missing course data from the web, scrape, publish, and clean up old data for ${detail.metadata.university_name} -- all automatically, with no further confirmation at any step. You'll be able to review exactly what it did afterward.`,
                  confirmLabel: "Run agent",
                  destructive: false,
                  onConfirm: async () => {
                    try {
                      const { run_id } = await api.runPipelineAgent([id]);
                      router.push(`/pipeline-agent/${run_id}`);
                    } catch (exc) {
                      setBanner({
                        type: "error",
                        title: "Run agent failed",
                        detail: exc instanceof Error ? exc.message : String(exc),
                      });
                    }
                  },
                })
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-line bg-white text-ink-nav font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
            >
              <IconActivity className="h-3.5 w-3.5" />
              Run agent
            </button>
            <button
              type="button"
              disabled={busy || queueActive}
              onClick={() =>
                confirmAction({
                  description: `Permanently delete ${detail.metadata.university_name} and everything stored for it? This can't be undone.`,
                  confirmLabel: "Delete",
                  onConfirm: () => run("Delete", () => api.deleteUniversity(id), { removesEntity: true }),
                })
              }
              className={`inline-flex items-center gap-1.5 h-8.5 px-3 rounded-[7px] border border-status-red-line bg-white text-status-red font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[rgba(225,29,72,.06)] ${busy || queueActive ? "opacity-50" : "opacity-100"}`}
            >
              <IconTrash className="h-3.5 w-3.5" />
              Delete
            </button>
          </div>
        </div>
      )}

      {scrapeQueue && (
        <div className="sticky top-15.5 z-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-primary-border bg-[#EEF2FB] py-3.5 px-4 shadow-[0_4px_14px_rgba(15,36,80,.12)]">
          <div className="flex items-center gap-2.5 text-[13px] font-semibold text-primary">
            <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
            <span>
              Reviewing {scrapeQueue.index + 1} of {scrapeQueue.total}:{" "}
              <span className="font-mono">{scrapeQueue.items[scrapeQueue.index].label}</span>
              {!busy &&
                ((detail?.pending_delta_fields.length ?? 0) > 0
                  ? " — resolve the flagged fields below to continue to the next source"
                  : " — moving to the next source…")}
            </span>
          </div>
          <SmallButton
            label="Stop"
            onClick={cancelSequentialScrape}
            className="bg-white text-ink-nav border border-line"
          />
        </div>
      )}

      {/* Banner -- literal per-type classes (not a template expression) so
          the static scanner picks them up despite banner.type being chosen
          at render time. Note the icon's own color intentionally differs
          from the text color in the "pending" case (health-amber icon,
          status-amber text) -- an existing distinction in this banner,
          preserved as-is, not unified with the Banner component on /alumni. */}
      {banner && bannerStyle && (
          <div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 ${bannerStyle.border} ${bannerStyle.bg}`}>
            <span className={`h-7 w-7 shrink-0 rounded-full flex items-center justify-center ${bannerStyle.iconBg} ${bannerStyle.iconColor}`}>
              {banner.type === "success" ? (
                <IconCheck className="h-3.5 w-3.5" />
              ) : (
                <IconX className="h-3.5 w-3.5" />
              )}
            </span>
            <div className={`flex-1 ${bannerStyle.textColor}`}>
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
        )}

      {loading ? (
        <LoadingState />
      ) : detail === null ? null : (
        <>
          <RequirementsCard id={id} metadata={detail.metadata} busy={busy} run={run} />
          <ChunksCard id={id} detail={detail} busy={busy} run={run} />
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
            selected={selectedPdfIds}
            onToggle={(pdfId) => setSelectedPdfIds((prev) => toggleIn(prev, pdfId))}
          />
          <section className="bg-white border border-line rounded-xl overflow-hidden">
            <div className="py-4 px-5 flex flex-wrap items-center gap-3">
              <div className="min-w-50">
                <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
                  Course PDFs
                </div>
                <div className="mt-1 text-[12.5px] text-ink-faint">
                  Structured per-course data sheets, managed on their own dedicated page.
                </div>
              </div>
              <Link
                href={`/course-entries/${id}`}
                className="ml-auto inline-flex items-center gap-1 h-8 px-3 rounded-md text-[12.5px] font-semibold font-sans bg-navy-deep text-white no-underline hover:bg-primary"
              >
                Manage course entries →
              </Link>
            </div>
          </section>
        </>
      )}
    </div>
  );
}

function summarize(result: unknown): string {
  if (result !== null && typeof result === "object") {
    const r = result as Record<string, unknown>;
    // An explicit pre-formatted detail wins over every heuristic below --
    // e.g. UploadPdfControl's multi-file summary ("3 of 5 uploaded — 2
    // failed: ..."), which no generic shape here could reconstruct.
    if (typeof r.detail === "string") return r.detail;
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
