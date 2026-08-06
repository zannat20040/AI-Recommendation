"use client";

import { useCallback, useEffect, useState } from "react";
import {
  api,
  ApiError,
  type AlumniProfile,
  type FieldSource,
  type StagedBatch,
  type StoredAlumni,
  type UniversitySummary,
} from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import {
  listPendingAttempts,
  recordAttemptSettled,
  recordAttemptStart,
  resumeUploadStatus,
} from "@/lib/uploadStatus";
import {
  IconAlert,
  IconCheck,
  IconRefresh,
  IconX,
} from "@/components/icons";


const REQUIRED_FIELD_LABELS: Record<string, string> = {
  previous_major: "Previous major",
  previous_degree_level: "Previous degree level",
  cgpa_or_grade_descriptor: "CGPA or grade descriptor",
  nationality_or_residence_country: "Nationality or current residence country",
};

function missingRequiredFields(profile: AlumniProfile): string[] {
  const reasons: string[] = [];
  if (!profile.alumni_previous_major) reasons.push("previous_major");
  if (!profile.alumni_previous_degree_level) reasons.push("previous_degree_level");
  if (profile.alumni_cgpa === null && !profile.alumni_grade_descriptor) {
    reasons.push("cgpa_or_grade_descriptor");
  }
  if (!profile.alumni_nationality && !profile.alumni_current_residence_country) {
    reasons.push("nationality_or_residence_country");
  }
  return reasons;
}

function friendlyExtractionError(raw: string): string {
  const tooLarge = raw.match(/^file is \d+ bytes; the limit is (\d+)$/);
  if (!tooLarge) return raw;
  const limitMb = Math.round(Number(tooLarge[1]) / (1024 * 1024));
  return `exceeds the ${limitMb}MB limit — compress it or split into separate files and try again.`;
}

// Literal per-type Tailwind classes (not built from a template expression)
// so the static scanner picks them up despite `type` being chosen at
// render time -- all four colors per type are exact matches for an
// existing design token at the same opacity, confirmed against
// docs/design-tokens.md before mapping.
const BANNER_CLASSES = {
  success: { border: "border-brand/30", bg: "bg-brand/10", iconBg: "bg-brand/25", text: "text-brand-tint" },
  pending: { border: "border-health-amber/30", bg: "bg-health-amber/10", iconBg: "bg-health-amber/25", text: "text-status-amber" },
  error: { border: "border-status-red/30", bg: "bg-status-red/10", iconBg: "bg-status-red/25", text: "text-status-red-tint" },
} as const;

function Banner({
  type,
  title,
  detail,
  onDismiss,
}: {
  type: "success" | "error" | "pending";
  title: string;
  detail?: string;
  onDismiss: () => void;
}) {
  const c = BANNER_CLASSES[type];
  return (
    <div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 ${c.border} ${c.bg}`}>
      <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${c.iconBg} ${c.text}`}>
        {type === "success" ? <IconCheck className="h-3.5 w-3.5" /> : type === "pending" ? <IconAlert className="h-3.5 w-3.5" /> : <IconX className="h-3.5 w-3.5" />}
      </span>
      <div className={`flex-1 ${c.text}`}>
        <p className="text-[13px] font-bold m-0">{title}</p>
        {detail && <p className="mt-0.75 text-[12px] font-medium opacity-85">{detail}</p>}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-transparent border-0 cursor-pointer opacity-60 hover:opacity-100"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedBatch[] | null>(null);
  const [recentlyStored, setRecentlyStored] = useState<StagedBatch[] | null>(null);
  const [message, setMessage] = useState<{ title: string; detail?: string; hasFailures: boolean } | null>(null);
  const [error, setError] = useState<{ title: string; detail: string } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [addingBatchIds, setAddingBatchIds] = useState<Set<string>>(new Set());
  const [resumeNotice, setResumeNotice] = useState<{ type: "success" | "error" | "pending"; title: string; detail?: string } | null>(null);
  const [reviewing, setReviewing] = useState<StagedBatch | null>(null);
  const [stored, setStored] = useState<StoredAlumni | null>(null);
  const [universities, setUniversities] = useState<UniversitySummary[]>([]);

  // Tab + search + pagination state for the unified UI
  const [tab, setTab] = useState<"all" | "pending" | "stored" | "deleted">("all");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [expandedBatches, setExpandedBatches] = useState<Set<string>>(new Set());
  const [narrow, setNarrow] = useState(false);
  const PER_PAGE = 4;

  useEffect(() => {
    function sync() { setNarrow(window.innerWidth < 940); }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  useEffect(() => {
    api.listUniversities().then(setUniversities).catch(() => setUniversities([]));
  }, []);

  const refresh = useCallback(async () => {
    try {
      const [p, s] = await Promise.all([api.alumniPending(), api.alumniStored()]);
      setPending(p);
      setRecentlyStored(s);
    } catch (exc) {
      setError({ title: "Couldn't load batches", detail: exc instanceof Error ? exc.message : String(exc) });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Upload-resume polling
  useEffect(() => {
    let cancelled = false;
    const attempts = listPendingAttempts();
    if (attempts.length === 0) return;
    setResumeNotice({ type: "pending", title: `Resuming ${attempts.length} upload attempt${attempts.length === 1 ? "" : "s"}…` });
    for (const attempt of attempts) {
      const attemptId = attempt.attemptId;
      resumeUploadStatus(attemptId)
        .then((result) => {
          if (cancelled) return;
          recordAttemptSettled(attemptId);
          if (result.kind === "done") {
            setMessage({ title: `Upload ${attemptId.slice(0, 8)} completed`, detail: "", hasFailures: false });
            void refresh();
          } else if (result.kind === "failed") {
            setError({ title: `Upload ${attemptId.slice(0, 8)} failed`, detail: result.error || "Unknown error" });
          }
        })
        .catch(() => {
          if (!cancelled) recordAttemptSettled(attemptId);
        });
    }
    const t = setTimeout(() => {
      if (!cancelled) setResumeNotice(null);
    }, 8000);
    return () => { cancelled = true; clearTimeout(t); };
  }, [refresh]);

  const upload = useCallback(
    async (fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      setUploading(true);
      const files = Array.from(fileList);
      const attemptId = crypto.randomUUID();
      recordAttemptStart({ attemptId, filenames: files.map((f) => f.name), kind: "bulk", startedAt: Date.now() });
      try {
        const result = await api.alumniBulkUpload(files, attemptId);
        recordAttemptSettled(attemptId);
        setMessage({
          title: `${result.documents.length} documents uploaded`,
          detail: `${result.documents.filter((d) => d.extraction_error).length} had extraction issues`,
          hasFailures: result.documents.some((d) => d.extraction_error),
        });
        await refresh();
      } catch (exc) {
        const detail = exc instanceof Error ? exc.message : String(exc);
        setError({ title: "Upload failed", detail });
      } finally {
        setUploading(false);
      }
    },
    [refresh],
  );

  const addDocuments = useCallback(
    async (batch: StagedBatch, fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      setAddingBatchIds((prev) => new Set(prev).add(batch.batch_id));
      try {
        await api.alumniAddDocuments(batch.batch_id, Array.from(fileList));
        setMessage({ title: "Documents added", detail: "Reopened for review", hasFailures: false });
        await refresh();
      } catch (exc) {
        setError({ title: "Failed to add documents", detail: exc instanceof Error ? exc.message : String(exc) });
      } finally {
        setAddingBatchIds((prev) => {
          const next = new Set(prev);
          next.delete(batch.batch_id);
          return next;
        });
      }
    },
    [refresh],
  );

  const discardBatch = useCallback(
    async (batch: StagedBatch) => {
      try {
        const result = await api.alumniDiscardBatch(batch.batch_id);
        setMessage({ title: "Batch discarded", detail: `${result.documents_deleted} documents deleted`, hasFailures: false });
        await refresh();
      } catch (exc) {
        setError({ title: "Failed to discard", detail: exc instanceof Error ? exc.message : String(exc) });
      }
    },
    [refresh],
  );

  const remergeBatch = useCallback(
    async (batch: StagedBatch) => {
      try {
        await api.alumniRemergeBatch(batch.batch_id);
        setMessage({ title: "Re-merge started", detail: "Refresh to see results", hasFailures: false });
        await refresh();
      } catch (exc) {
        setError({ title: "Re-merge failed", detail: exc instanceof Error ? exc.message : String(exc) });
      }
    },
    [refresh],
  );

  const deleteProfile = useCallback(
    async (batch: StagedBatch) => {
      if (!batch.alumni_id) return;
      try {
        const result = await api.alumniDeleteProfile(batch.alumni_id);
        setMessage({
          title: "Profile deleted",
          detail: `${result.batches_unlinked} batches unlinked`,
          hasFailures: !result.success,
        });
        await refresh();
      } catch (exc) {
        setError({ title: "Delete failed", detail: exc instanceof Error ? exc.message : String(exc) });
      }
    },
    [refresh],
  );

  const allBatches: StagedBatch[] = [
    ...(pending ?? []),
    ...(recentlyStored ?? []),
  ];

  // Pending batches: always shown in full (no pagination), filtered by search
  const pendingFiltered = (pending ?? []).filter((b) => {
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    const uni = universities.find((u) => u.master_university_id === b.existing_outcome?.master_university_id);
    return (
      b.batch_id.toLowerCase().includes(q) ||
      (uni?.university_name ?? "").toLowerCase().includes(q) ||
      (b.existing_outcome?.enrolled_course ?? "").toLowerCase().includes(q) ||
      b.documents.some((d) => d.original_filename.toLowerCase().includes(q))
    );
  });

  // Stored batches: paginated, filtered by search + tab
  const storedFiltered = (recentlyStored ?? []).filter((b) => {
    // Tab filter: "deleted" tab shows only profile-deleted batches (no alumni_id)
    if (tab === "deleted") return !b.alumni_id;
    // Don't include pending batches in stored card
    if (b.review_status !== "stored") return false;
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    const uni = universities.find((u) => u.master_university_id === b.existing_outcome?.master_university_id);
    return (
      b.batch_id.toLowerCase().includes(q) ||
      (uni?.university_name ?? "").toLowerCase().includes(q) ||
      (b.existing_outcome?.enrolled_course ?? "").toLowerCase().includes(q) ||
      b.documents.some((d) => d.original_filename.toLowerCase().includes(q))
    );
  });

  const totalPages = Math.max(1, Math.ceil(storedFiltered.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = storedFiltered.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);

  const counts = {
    all: allBatches.length,
    pending: (pending ?? []).length,
    stored: (recentlyStored ?? []).length,
    deleted: (recentlyStored ?? []).filter((b) => !b.alumni_id).length,
  };

  const tabs = [
    { key: "all" as const, label: "All batches", count: counts.all },
    { key: "pending" as const, label: "Awaiting review", count: counts.pending },
    { key: "stored" as const, label: "Stored", count: counts.stored },
    { key: "deleted" as const, label: "Profile deleted", count: counts.deleted },
  ];

  // Called by BatchTable -- resolve display info for a stored batch's outcome
  function uniInfo(batch: StagedBatch) {
    const outcome = batch.existing_outcome;
    if (outcome) {
      const uni = universities.find((u) => u.master_university_id === outcome.master_university_id);
      return {
        name: uni ? `${uni.university_name}` : "Not set",
        country: uni?.country,
        course: outcome.enrolled_course || "Not set",
      };
    }
    // existing_outcome is only ever null here for one of two real states:
    // a batch that's genuinely never been reviewed, or a stored batch whose
    // profile was since deleted (the backend can't look up an outcome
    // without an alumni_id) -- review_status is the real signal to tell
    // them apart, not alumni_id alone.
    if (batch.review_status === "stored") {
      return { name: "Profile deleted", course: "Confirming a new outcome will create a new record" };
    }
    return { name: "Unassigned — awaiting review", course: "Outcome not confirmed yet" };
  }

  function renderBatchRow(batch: StagedBatch) {
    const isOpen = expandedBatches.has(batch.batch_id);
    // Real backend values (docs/schema.sql): pending_review | reviewed | stored.
    // "reviewed" means the profile step is done but the outcome isn't mapped
    // yet -- it's still awaiting action, same as pending_review.
    const notStored = batch.review_status !== "stored";
    const isReviewed = batch.review_status === "reviewed";
    const profileDeleted = batch.review_status === "stored" && !batch.alumni_id;
    const hasMergeError = !!batch.merge_error;
    const info = uniInfo(batch);
    const totalPii = batch.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
    const failedCount = batch.documents.filter((doc) => doc.extraction_error !== null).length;
    const newDocIds = newlyAddedDocIds(batch);
    const isAdding = addingBatchIds.has(batch.batch_id);

    // Literal per-branch Tailwind classes (not a template expression) for
    // the same static-scanning reason as BANNER_CLASSES above. #C51739
    // (profile-deleted) has no matching design token, so it stays an
    // arbitrary-value class like every other one-off color in this file.
    const statusInfo = notStored
      ? { label: isReviewed ? "Reviewed — needs outcome" : "Pending review", dotClassName: "bg-health-amber", colorClassName: "text-status-amber" }
      : profileDeleted
        ? { label: "Deleted", dotClassName: "bg-status-red", colorClassName: "text-[#C51739]" }
        : { label: "Stored", dotClassName: "bg-status-green-dot", colorClassName: "text-status-green" };

    return (
      <div key={batch.batch_id} className="border-b border-[#F2F4F8]">
        <div
          onClick={() => setExpandedBatches((prev) => { const next = new Set(prev); if (next.has(batch.batch_id)) next.delete(batch.batch_id); else next.add(batch.batch_id); return next; })}
          className="flex items-center gap-4 py-3.5 px-5 cursor-pointer hover:bg-surface-subtle"
        >
          <div className="flex-1 min-w-0">
            <div className={`text-[14px] font-semibold whitespace-nowrap overflow-hidden text-ellipsis ${profileDeleted ? "text-[#8A93A3]" : "text-ink-strong"}`}>{info.name}</div>
            <div className="mt-0.75 text-[12.5px] text-ink-faint whitespace-nowrap overflow-hidden text-ellipsis">{info.course}{info.country ? ` · ${info.country}` : ""}</div>
            {hasMergeError && (
              <div className="mt-0.75 text-[11.5px] font-semibold text-status-red-tint whitespace-nowrap overflow-hidden text-ellipsis">
                AI merge failed: {batch.merge_error}
              </div>
            )}
          </div>
          <div className="sm:w-44 flex-none flex items-center gap-1.75 text-ink-nav">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className={`transition-transform duration-[.12s] ease-[ease] ${isOpen ? "rotate-90" : "rotate-0"}`}><path d="m9 18 6-6-6-6"></path></svg>
            <span className="hidden sm:inline text-[12.5px]">{batch.documents.length === 1 ? "1 file" : `${batch.documents.length} files`}</span>
            {failedCount > 0 && (
              <span className="hidden sm:inline text-[10.5px] font-bold text-status-red bg-status-red/10 rounded-full py-px px-1.75 whitespace-nowrap">
                {failedCount} failed
              </span>
            )}
          </div>
          <div className="w-26 flex-none">
            <span className={`inline-flex items-center gap-1.75 text-[12.5px] font-semibold ${statusInfo.colorClassName}`}>
              <span className={`h-1.5 w-1.5 rounded-full flex-none ${statusInfo.dotClassName}`} />
              {statusInfo.label}
            </span>
          </div>
          <div className="w-55 flex-none flex justify-end gap-1.5">
            {notStored && (
              <button type="button" onClick={(e) => { e.stopPropagation(); setReviewing(batch); }}
                className="h-7.5 px-3 rounded-md border-0 bg-navy-deep text-white font-sans text-[12px] font-semibold cursor-pointer hover:bg-primary"
              >{isReviewed ? "Map outcome" : "Review"}</button>
            )}
            {hasMergeError && (
              <button type="button" title="Retry merge"
                onClick={(e) => { e.stopPropagation(); void remergeBatch(batch); }}
                className="grid place-items-center h-7.5 w-7.5 rounded-md border border-health-amber/40 bg-health-amber/12 text-status-amber cursor-pointer hover:bg-health-amber/20"
              >
                <IconRefresh className="h-3.5 w-3.5" />
              </button>
            )}
            <button type="button" title={isAdding ? "Adding…" : "Add files"} disabled={isAdding}
              onClick={(e) => {
                e.stopPropagation();
                const input = document.createElement("input");
                input.type = "file"; input.multiple = true; input.accept = ".pdf,.txt,.docx";
                input.onchange = () => {
                  if (input.files) {
                    if (batch.review_status === "stored") {
                      confirmAction({ description: "Adding documents reopens this batch for review and amends the existing record instead of creating a duplicate.", confirmLabel: "Add files", onConfirm: () => addDocuments(batch, input.files) });
                    } else { void addDocuments(batch, input.files); }
                  }
                };
                input.click();
              }}
              className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-[#D6E0F3] bg-[#EEF3FC] text-primary hover:bg-[#E2EAFA] hover:border-[#BFD0EC] ${isAdding ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
            >
              {isAdding ? (
                <span className="inline-block h-3.25 w-3.25 border-2 border-current border-t-transparent rounded-full animate-[spin_0.8s_linear_infinite]" />
              ) : (
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>
              )}
            </button>
            {/* Matches the old BatchTable exactly: a not-yet-stored batch can
                always be discarded (confirmed first); a stored batch can only
                be deleted while it still has a linked profile. A stored batch
                whose profile was already deleted gets no action here -- that
                state is terminal, same as before. */}
            {(notStored || batch.alumni_id) && (
              <button type="button" title={notStored ? "Discard batch" : "Delete profile"}
                onClick={(e) => {
                  e.stopPropagation();
                  if (notStored) {
                    confirmAction({
                      description: `Discard batch ${batch.batch_id}? This permanently deletes ${batch.documents.length} document(s) and cannot be undone.`,
                      confirmLabel: "Discard",
                      onConfirm: () => discardBatch(batch),
                    });
                  } else {
                    confirmAction({
                      description: `Permanently delete alumni profile ${batch.alumni_id}? This hard-deletes the Pinecone vector and the Postgres row and cannot be undone.`,
                      confirmLabel: "Delete",
                      onConfirm: () => deleteProfile(batch),
                    });
                  }
                }}
                className="grid place-items-center h-7.5 w-7.5 rounded-md border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] cursor-pointer hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
              >
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path></svg>
              </button>
            )}
          </div>
        </div>
        {isOpen && (
          <div className="pt-1 px-5 pb-4.5 flex flex-wrap gap-6.5 animate-[fin_0.16s_ease-out]">
            <div className="flex-[1_1_380px] min-w-0 flex flex-col border-t border-[#F2F4F8]">
              {batch.documents.map((doc) => {
                const isNewDoc = newDocIds.has(doc.upload_id);
                return (
                  <div key={doc.upload_id} className="flex items-center gap-2.5 py-2 border-b border-[#F6F8FB]">
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#C0C6D2" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="flex-none"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"></path><path d="M14 2v6h6"></path></svg>
                    <span className="flex-1 min-w-0 font-mono text-[11.5px] text-ink-nav whitespace-nowrap overflow-hidden text-ellipsis">{doc.original_filename}</span>
                    {isNewDoc && <span className="text-[11px] text-status-amber font-medium">amended</span>}
                    {doc.extraction_error && <span className="text-[11px] text-status-red">{friendlyExtractionError(doc.extraction_error)}</span>}
                  </div>
                );
              })}
            </div>
            <div className="min-w-50 flex-[1_1_240px] border-t border-[#F2F4F8] pt-2">
              <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Intake</span><span className="text-[12px] text-ink">{batch.existing_outcome?.intake || "Not set"}</span></div>
              <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">PII stripped</span><span className="font-mono text-[12px] text-ink">{totalPii} spans</span></div>
              <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Batch id</span><span className="font-mono text-[11.5px] text-ink-subtle">{batch.batch_id}</span></div>
              <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Uploaded</span><span className="text-[12px] text-ink">{batch.stored_at ? new Date(batch.stored_at).toLocaleDateString() : "—"}</span></div>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="w-full max-w-[1120px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-22.5 flex flex-col gap-5.5">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-65">
          <h1 className="m-0 font-display text-[clamp(23px,3vw,28px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.15]">Alumni pipeline</h1>
          <p className="mt-1.5 mb-0 text-[13.5px] text-ink-muted max-w-[58ch] text-pretty">
            One batch per student. Files are PII-stripped before extraction; raw documents are never stored.
          </p>
        </div>
      </div>

      {/* Drop zone */}
      <label
        className={`flex items-center gap-3 border border-dashed border-primary-border rounded-[10px] py-3.25 px-4 bg-white transition-[border-color,background] duration-[.12s] ease-[ease] hover:border-primary hover:bg-[#F7F9FF] ${uploading ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
      >
        <input
          type="file"
          multiple
          accept=".pdf,.txt,.docx"
          disabled={uploading}
          onChange={(event) => {
            void upload(event.target.files);
            event.target.value = "";
          }}
          className="hidden"
        />
        {uploading ? (
          <>
            <span className="inline-block h-4 w-4 flex-none border-2 border-line border-t-primary rounded-full animate-[spin_0.8s_linear_infinite]" />
            <span className="text-[13px] font-semibold text-primary">Uploading and extracting…</span>
          </>
        ) : (
          <>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#7D8799" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="flex-none"><path d="M12 16V4"></path><path d="m7 9 5-5 5 5"></path><path d="M20 16v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3"></path></svg>
            <span className="text-[13px] text-ink-nav">
              Drop all of one student&apos;s files here, or <span className="text-primary font-semibold">browse</span>
            </span>
          </>
        )}
        <span className="ml-auto font-mono text-[11px] text-ink-subtle">pdf · txt · docx</span>
      </label>

      {/* Banners */}
      {resumeNotice && (
        <Banner type={resumeNotice.type} title={resumeNotice.title} detail={resumeNotice.detail} onDismiss={() => setResumeNotice(null)} />
      )}
      {message && (
        <Banner type={message.hasFailures ? "error" : "success"} title={message.title} detail={message.detail} onDismiss={() => setMessage(null)} />
      )}
      {error && (
        <Banner type="error" title={error.title} detail={error.detail} onDismiss={() => setError(null)} />
      )}

      {stored && (
        <div className="rounded-badge border border-brand/30 bg-brand/10 p-4">
          <div className="flex flex-wrap items-center gap-2.5 mb-2">
            <span className="rounded-full py-0.75 px-2.25 text-[11px] font-semibold text-brand bg-brand/15 whitespace-nowrap">stored</span>
            <span className="font-mono text-[12px] text-ink-muted">{stored.alumni_id}</span>
            {!stored.embedding_synced && (
              <span className="rounded-full py-0.75 px-2.25 text-[11px] font-semibold text-status-red bg-status-red/12 whitespace-nowrap">embedding failed — orphaned, retry later</span>
            )}
          </div>
          <p className="text-[13px] font-semibold text-brand-tint m-0">{stored.enrolled_course}, {stored.intake} — full profile in Postgres; only the id + story embedding went to Pinecone.</p>
          <p className="mt-2 text-[13px] italic text-ink-muted">{stored.success_story}</p>
        </div>
      )}

      {/* Tabs + search */}
      <div className="flex flex-wrap items-center gap-4.5 border-b border-line">
        <div className="flex flex-wrap gap-4.5">
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => { setTab(t.key); setPage(1); }}
              className={`border-0 bg-transparent pb-2.75 font-sans text-[13px] cursor-pointer hover:text-[#101B33] ${
                tab === t.key ? "font-semibold text-ink-strong shadow-[inset_0_-2px_0_#17356E]" : "font-medium text-ink-faint shadow-none"
              }`}
            >
              {t.label}{" "}
              <span className="text-[#A7AEBC] font-medium">{t.count}</span>
            </button>
          ))}
        </div>
        <div className="ml-auto pb-1.75 relative min-w-50">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" className="absolute left-0 top-2"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
          <input
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder="Search batches"
            className="w-full h-6.5 border-0 border-b border-transparent bg-transparent pl-5.5 font-sans text-[13px] text-ink outline-none focus:border-b-[#E4E7EF]"
          />
        </div>
      </div>

      {/* Pending batches card */}
      {(tab === "all" || tab === "pending") && (
        <div className="min-w-0 bg-white border border-[#EADFC4] rounded-xl">
          <div className="pt-3.75 px-5 pb-3.25 border-b border-[#EEF0F5]">
            <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">Awaiting review</div>
            <div className="mt-1 text-[12.5px] text-ink-faint max-w-[76ch] text-pretty">Confirm an outcome for these batches, or discard them.</div>
          </div>
          {pending === null ? (
            <div className="py-12 px-5 text-center">
              <span className="inline-block h-8 w-8 border-[3px] border-line border-t-primary rounded-full animate-[spin_0.8s_linear_infinite]" />
            </div>
          ) : pendingFiltered.length === 0 ? (
            <div className="py-12 px-5 text-center">
              <div className="font-display text-[15px] font-semibold text-ink-strong">Nothing pending — every batch has been reviewed</div>
              <div className="mt-1.25 text-[12.5px] text-ink-faint">Upload a new student&apos;s documents to get started.</div>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <div className="min-w-105">
                <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle">
                  <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Batch</span>
                  <span className="hidden sm:block sm:w-44 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Files</span>
                  <span className="w-26 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
                  <span className="w-55 flex-none" />
                </div>
                {pendingFiltered.map((batch) => renderBatchRow(batch))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Stored batches card */}
      {(tab === "all" || tab === "stored" || tab === "deleted") && (
        <div className="min-w-0 bg-white border border-line rounded-xl">
          <div className="pt-3.75 px-5 pb-3.25 border-b border-[#EEF0F5]">
            <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">Recently stored</div>
            <div className="mt-1 text-[12.5px] text-ink-faint max-w-[76ch] text-pretty">A document found after storage can be added to its batch — that reopens it for review and amends the existing record instead of creating a duplicate. If the profile was deleted, confirming an outcome creates a new record.</div>
          </div>
          {pending === null || recentlyStored === null ? (
            <div className="py-12 px-5 text-center">
              <span className="inline-block h-8 w-8 border-[3px] border-line border-t-primary rounded-full animate-[spin_0.8s_linear_infinite]" />
            </div>
          ) : storedFiltered.length === 0 ? (
            <div className="py-12 px-5 text-center">
              <div className="font-display text-[15px] font-semibold text-ink-strong">No batches match this filter</div>
              <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
            </div>
          ) : (
            <>
              <div className="overflow-x-auto">
                <div className="min-w-105">
                  <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle">
                    <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Batch</span>
                    <span className="hidden sm:block sm:w-44 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Files</span>
                    <span className="w-26 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
                    <span className="w-55 flex-none" />
                  </div>
                  {paginated.map((batch) => renderBatchRow(batch))}
                </div>
              </div>
              {storedFiltered.length > 0 && (
                <div
                  className={`fixed right-0 bottom-0 z-15 flex flex-wrap items-center gap-3 py-3 px-[clamp(16px,3vw,32px)] bg-white/92 backdrop-blur-[10px] border-t border-line ${narrow ? "left-17.5" : "left-62.5"}`}
                >
                  <span className="text-[12.5px] text-ink-faint">
                    Showing {Math.min((currentPage - 1) * PER_PAGE + 1, storedFiltered.length)}–{Math.min(currentPage * PER_PAGE, storedFiltered.length)} of {storedFiltered.length} batches
                  </span>
                  <div className="ml-auto flex items-center gap-1.5">
                    <button
                      type="button" title="Previous" disabled={currentPage <= 1}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage > 1 ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                    >
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
                    </button>
                    {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
                      <button key={n} type="button" onClick={() => setPage(n)}
                        className={`min-w-7.5 h-7.5 px-2.25 rounded-md border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
                          n === currentPage ? "border-navy-deep bg-navy-deep text-white" : "border-line bg-white text-ink-nav"
                        }`}
                      >{n}</button>
                    ))}
                    <button
                      type="button" title="Next" disabled={currentPage >= totalPages}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                      className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage < totalPages ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                    >
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m9 18 6-6-6-6"></path></svg>
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* Empty state: no batches at all */}
      {pending !== null && recentlyStored !== null && pendingFiltered.length === 0 && storedFiltered.length === 0 && (
        <div className="bg-white border border-line rounded-xl">
          <div className="py-12 px-5 text-center">
            <div className="font-display text-[15px] font-semibold text-ink-strong">No batches match this filter</div>
            <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
          </div>
        </div>
      )}

      {reviewing && (
        <ReviewModal
          batch={reviewing}
          onClose={() => setReviewing(null)}
          onStored={(record) => {
            setStored(record);
            setReviewing(null);
            void refresh();
          }}
          onReviewed={() => void refresh()}
        />
      )}
    </div>
  );
}

function newlyAddedDocIds(batch: StagedBatch): Set<string> {
  if (!batch.has_late_append || batch.documents.length < 2) return new Set();
  const sorted = [...batch.documents].sort((a, b) => a.created_at.localeCompare(b.created_at));
  let splitIndex = 0;
  let largestGap = -Infinity;
  for (let i = 1; i < sorted.length; i++) {
    const gap = new Date(sorted[i].created_at).getTime() - new Date(sorted[i - 1].created_at).getTime();
    if (gap > largestGap) {
      largestGap = gap;
      splitIndex = i;
    }
  }
  return new Set(sorted.slice(splitIndex).map((d) => d.upload_id));
}

// ==========================================================================
const EMPTY_PROFILE: AlumniProfile = {
  alumni_previous_major: null,
  alumni_previous_degree_level: null,
  alumni_cgpa: null,
  alumni_grade_descriptor: null,
  alumni_previous_degree_completion_year: null,
  alumni_english_test_type: null,
  alumni_english_test_score: null,
  alumni_moi_accepted: false,
  alumni_english_requirement_waived: false,
  alumni_nationality: null,
  alumni_current_residence_country: null,
  alumni_work_experience_years: 0,
  alumni_publications_count: 0,
  alumni_got_scholarship: false,
  alumni_scholarship_amount: 0,
  alumni_original_pref_countries: [],
  alumni_visa_rejection_history: [],
  alumni_preferred_subjects: [],
  alumni_preferred_intakes: [],
};

function FieldSourceTag({ source }: { source: FieldSource | null }) {
  if (!source || source.sources.length === 0) return null;
  return (
    <span
      className={`inline-flex flex-wrap items-center gap-1 text-[10.5px] font-medium font-mono max-w-full ${
        // amber (conflicting) vs. design-tokens.md's --color-primary navy (agreeing)
        source.conflicting ? "text-status-amber" : "text-primary"
      }`}
    >
      {source.conflicting && <span className="h-1.25 w-1.25 rounded-full bg-health-amber flex-none" />}
      {source.sources.map((s, i) => (
        <span key={s.upload_id} className="[word-break:break-word]">{s.original_filename}{i < source.sources.length - 1 ? ", " : ""}</span>
      ))}
    </span>
  );
}

// The merge step resolves certain fields TOGETHER from the same source
// document(s) (see alumni_merge.py's _BUNDLE_FIELDS/_PAIRED_FIELDS) and
// deliberately gives them all the same field_sources entry -- without this
// wrapper, several differently-labeled fields showing identical reference
// tags reads as a bug rather than the intentional "resolved as one unit"
// design it actually is.
function BundleGroup({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="col-span-full flex flex-col gap-2.5 p-3 border border-line rounded-badge bg-surface-subtle">
      <span className="text-[10.5px] font-bold tracking-[0.06em] uppercase text-ink-subtle">
        {label}
      </span>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-3">
        {children}
      </div>
    </div>
  );
}

function Checkbox({
  checked,
  onChange,
  label,
  source,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  source?: FieldSource | null;
}) {
  return (
    <label className="flex flex-wrap items-center gap-2 min-w-0 cursor-pointer text-[13px] text-ink">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="h-4 w-4 accent-primary cursor-pointer flex-none" />
      {label}
      {source !== undefined && <FieldSourceTag source={source} />}
    </label>
  );
}

function coalesceProfile(...sources: (Partial<AlumniProfile> | null | undefined)[]): AlumniProfile {
  const result = { ...EMPTY_PROFILE };
  for (const src of sources) {
    if (!src) continue;
    for (const key of Object.keys(result) as (keyof AlumniProfile)[]) {
      if (result[key] === null || result[key] === false || result[key] === 0 || (Array.isArray(result[key]) && result[key].length === 0)) {
        const val = src[key];
        if (val !== undefined && val !== null) {
          result[key] = val as never;
        }
      }
    }
  }
  return result;
}

function ReviewModal({
  batch,
  onClose,
  onStored,
  onReviewed,
}: {
  batch: StagedBatch;
  onClose: () => void;
  onStored: (record: StoredAlumni) => void;
  onReviewed: () => void;
}) {
  const [profile, setProfile] = useState<AlumniProfile>(() => {
    const merged = batch.merged_profile ?? EMPTY_PROFILE;
    const confirmed = batch.confirmed_profile ?? EMPTY_PROFILE;
    return coalesceProfile(merged, confirmed);
  });
  // Reopening an already-reviewed batch (profile confirmed, outcome not yet
  // mapped) should land straight on the outcome step, not restart review.
  const [step, setStep] = useState<"review" | "outcome">(
    batch.review_status === "reviewed" ? "outcome" : "review",
  );
  const [universities, setUniversities] = useState<UniversitySummary[]>([]);
  const [outcome, setOutcome] = useState({
    master_university_id: batch.existing_outcome?.master_university_id ?? "",
    enrolled_course: batch.existing_outcome?.enrolled_course ?? "",
    intake: batch.existing_outcome?.intake ?? "",
    degree_level: batch.existing_outcome?.degree_level ?? "masters",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.listUniversities().then(setUniversities).catch(() => setUniversities([]));
  }, []);

  async function confirmReview() {
    setBusy(true);
    setError(null);
    try {
      await api.alumniReview(batch.batch_id, profile);
      setStep("outcome");
      onReviewed();
    } catch (exc) {
      // Fallback display only: the disabled button below should normally
      // prevent this call from firing at all while `missing` is non-empty.
      if (exc instanceof ApiError && exc.reasons) {
        setError(`Missing: ${exc.reasons.map((r) => REQUIRED_FIELD_LABELS[r] ?? r).join(", ")}`);
      } else {
        setError(exc instanceof Error ? exc.message : String(exc));
      }
    } finally {
      setBusy(false);
    }
  }

  async function confirmOutcome() {
    setBusy(true);
    setError(null);
    try {
      const record = await api.alumniOutcome(batch.batch_id, outcome);
      onStored(record);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  }

  const missing = missingRequiredFields(profile);
  const failedDocs = batch.documents.filter((doc) => doc.extraction_error !== null);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-[3px]" onClick={onClose}>
      <div
        className="bg-white rounded-[20px] max-w-[640px] w-[calc(100%-32px)] max-h-[90vh] overflow-auto p-7"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex justify-between items-center mb-5">
          <h2 className="m-0 font-display text-[18px] font-bold text-ink-strong">{step === "review" ? "Review extracted profile" : "Confirm outcome"}</h2>
          <button type="button" onClick={onClose} className="bg-transparent border-0 cursor-pointer text-ink-muted p-1"><IconX className="h-5 w-5" /></button>
        </div>

        {failedDocs.length > 0 && (
          <div className="mb-4 flex items-start gap-2 py-3 px-3.5 rounded-badge border border-status-red/28 bg-status-red/8 text-status-red-tint">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p className="m-0 text-[12.5px] font-semibold leading-[1.5]">
              Extraction failed for {failedDocs.map((d) => d.original_filename).join(", ")} — the file may be corrupted or password-protected. Retry the upload or enter its fields manually below.
            </p>
          </div>
        )}
        {batch.has_late_append && (
          <div className="mb-4 py-3 px-3.5 rounded-badge border border-health-amber/30 bg-health-amber/8 text-status-amber text-[12.5px] font-semibold leading-[1.5]">
            These new documents could not be cross-checked against earlier documents in this batch for name redaction — please double-check the newly added document(s) before confirming.
          </div>
        )}
        {batch.merge_error && (
          <div className="mb-4 py-3 px-3.5 rounded-badge border border-status-red/28 bg-status-red/8 text-status-red-tint text-[12.5px] font-semibold leading-[1.5]">
            The AI merge failed ({batch.merge_error}) — the fields below reflect the last successful merge, or are empty if it has never succeeded. Close this and use &quot;Retry merge&quot; on the batch list, or correct the fields manually below.
          </div>
        )}
        {error && (
          <div className="mb-4 py-2.5 px-3.5 rounded-badge border border-status-red/30 bg-status-red/10 text-status-red-tint text-[13px]">{error}</div>
        )}

        {step === "review" ? (
          <>
            <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-3 mb-4">
              <BundleGroup label="Degree record — resolved together from the same document(s)">
                <LabeledInput label="Previous major" value={profile.alumni_previous_major ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_previous_major: v || null }))} source={batch.field_sources.alumni_previous_major} />
                <LabeledInput label="Previous degree level" value={profile.alumni_previous_degree_level ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_previous_degree_level: v || null }))} source={batch.field_sources.alumni_previous_degree_level} />
                <LabeledNumber label="CGPA" value={profile.alumni_cgpa} onChange={(v) => setProfile((p) => ({ ...p, alumni_cgpa: v }))} source={batch.field_sources.alumni_cgpa} step={0.01} />
                <LabeledInput label="Grade descriptor" value={profile.alumni_grade_descriptor ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_grade_descriptor: v || null }))} source={batch.field_sources.alumni_grade_descriptor} />
                <LabeledNumber label="Completion year" value={profile.alumni_previous_degree_completion_year} onChange={(v) => setProfile((p) => ({ ...p, alumni_previous_degree_completion_year: v }))} source={batch.field_sources.alumni_previous_degree_completion_year} />
              </BundleGroup>
              <BundleGroup label="English test — resolved together from the same document(s)">
                <LabeledInput label="English test type" value={profile.alumni_english_test_type ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_english_test_type: (v || null) as "ielts" | "pte" | "toefl" | "other" | null }))} source={batch.field_sources.alumni_english_test_type} />
                <LabeledNumber label="Test score" value={profile.alumni_english_test_score} onChange={(v) => setProfile((p) => ({ ...p, alumni_english_test_score: v }))} source={batch.field_sources.alumni_english_test_score} step={0.5} />
              </BundleGroup>
              <Checkbox checked={profile.alumni_moi_accepted ?? false} onChange={(v) => setProfile((p) => ({ ...p, alumni_moi_accepted: v }))} label="MOI accepted" source={batch.field_sources.alumni_moi_accepted} />
              <Checkbox checked={profile.alumni_english_requirement_waived ?? false} onChange={(v) => setProfile((p) => ({ ...p, alumni_english_requirement_waived: v }))} label="English waived" source={batch.field_sources.alumni_english_requirement_waived} />
              <Checkbox checked={profile.alumni_got_scholarship ?? false} onChange={(v) => setProfile((p) => ({ ...p, alumni_got_scholarship: v }))} label="Got scholarship" source={batch.field_sources.alumni_got_scholarship} />
              <LabeledInput label="Nationality" value={profile.alumni_nationality ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_nationality: v || null }))} source={batch.field_sources.alumni_nationality} />
              <LabeledInput label="Residence country" value={profile.alumni_current_residence_country ?? ""} onChange={(v) => setProfile((p) => ({ ...p, alumni_current_residence_country: v || null }))} source={batch.field_sources.alumni_current_residence_country} />
              <LabeledNumber label="Work experience (years)" value={profile.alumni_work_experience_years} onChange={(v) => setProfile((p) => ({ ...p, alumni_work_experience_years: v ?? 0 }))} source={batch.field_sources.alumni_work_experience_years} />
              <LabeledNumber label="Publications" value={profile.alumni_publications_count} onChange={(v) => setProfile((p) => ({ ...p, alumni_publications_count: v ?? 0 }))} source={batch.field_sources.alumni_publications_count} />
              <LabeledNumber label="Scholarship amount" value={profile.alumni_scholarship_amount} onChange={(v) => setProfile((p) => ({ ...p, alumni_scholarship_amount: v ?? 0 }))} source={batch.field_sources.alumni_scholarship_amount} />
              <LabeledInput
                label="Originally preferred countries (comma-separated)"
                value={profile.alumni_original_pref_countries.join(", ")}
                onChange={(v) => setProfile((p) => ({ ...p, alumni_original_pref_countries: v.split(",").map((s) => s.trim()).filter(Boolean) }))}
                source={batch.field_sources.alumni_original_pref_countries}
              />
              <LabeledInput
                label="Visa rejection history (countries, comma-separated)"
                value={profile.alumni_visa_rejection_history.join(", ")}
                onChange={(v) => setProfile((p) => ({ ...p, alumni_visa_rejection_history: v.split(",").map((s) => s.trim()).filter(Boolean) }))}
                source={batch.field_sources.alumni_visa_rejection_history}
              />
              <LabeledInput
                label="Originally preferred subjects (comma-separated)"
                value={profile.alumni_preferred_subjects.join(", ")}
                onChange={(v) => setProfile((p) => ({ ...p, alumni_preferred_subjects: v.split(",").map((s) => s.trim()).filter(Boolean) }))}
                source={batch.field_sources.alumni_preferred_subjects}
              />
              <LabeledInput
                label="Originally preferred intakes (comma-separated)"
                value={profile.alumni_preferred_intakes.join(", ")}
                onChange={(v) => setProfile((p) => ({ ...p, alumni_preferred_intakes: v.split(",").map((s) => s.trim()).filter(Boolean) }))}
                source={batch.field_sources.alumni_preferred_intakes}
              />
            </div>
            {missing.length > 0 && (
              <div className="mb-4 text-[12px] text-status-amber">
                Missing: {missing.map((k) => REQUIRED_FIELD_LABELS[k]).join(", ")}
              </div>
            )}
            <div className="flex justify-end gap-2.5">
              <button type="button" onClick={onClose} className="h-9.5 px-4 rounded-[7px] border border-line bg-white text-ink-muted font-sans text-[12.5px] font-semibold cursor-pointer">Cancel</button>
              <button type="button" onClick={confirmReview} disabled={busy || missing.length > 0} className={`h-9.5 px-4 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer ${busy || missing.length > 0 ? "opacity-50" : "opacity-100"}`}>Confirm profile</button>
            </div>
          </>
        ) : (
          <>
            <div className="flex flex-col gap-3.5 mb-4">
              <LabeledSelect
                label="University"
                value={outcome.master_university_id}
                onChange={(v) => setOutcome((o) => ({ ...o, master_university_id: v }))}
                options={universities.map((u) => ({ value: u.master_university_id, label: `${u.university_name} (${u.country ?? ""})` }))}
              />
              <label className="flex flex-col gap-1">
                <span className="text-[11px] font-semibold text-ink-muted">Country</span>
                <div className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-surface-subtle font-sans text-[13px] text-ink-muted box-border flex items-center">
                  {outcome.master_university_id
                    ? universities.find((u) => u.master_university_id === outcome.master_university_id)?.country ?? "Not on file"
                    : "— select a university —"}
                </div>
              </label>
              <LabeledInput label="Enrolled course" value={outcome.enrolled_course} onChange={(v) => setOutcome((o) => ({ ...o, enrolled_course: v }))} source={null} />
              <LabeledInput label="Intake" value={outcome.intake} onChange={(v) => setOutcome((o) => ({ ...o, intake: v }))} source={null} />
              <LabeledInput label="Degree level" value={outcome.degree_level} onChange={(v) => setOutcome((o) => ({ ...o, degree_level: v }))} source={null} />
            </div>
            <div className="flex justify-end gap-2.5">
              <button type="button" onClick={() => setStep("review")} className="h-9.5 px-4 rounded-[7px] border border-line bg-white text-ink-muted font-sans text-[12.5px] font-semibold cursor-pointer">Back</button>
              <button
                type="button"
                onClick={confirmOutcome}
                disabled={busy || !outcome.master_university_id || !outcome.enrolled_course || !outcome.intake}
                className={`h-9.5 px-4 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer ${
                  busy || !outcome.master_university_id || !outcome.enrolled_course || !outcome.intake ? "opacity-50" : "opacity-100"
                }`}
              >Confirm outcome</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function LabeledInput({
  label,
  value,
  onChange,
  source,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  source: FieldSource | null;
}) {
  return (
    <label className="flex flex-col gap-1 min-w-0">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
      />
      <FieldSourceTag source={source} />
    </label>
  );
}

function LabeledNumber({
  label,
  value,
  onChange,
  source,
  step,
}: {
  label: string;
  value: number | null;
  onChange: (v: number | null) => void;
  source: FieldSource | null;
  step?: number;
}) {
  return (
    <label className="flex flex-col gap-1 min-w-0">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <input
        type="number"
        step={step}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
      />
      <FieldSourceTag source={source} />
    </label>
  );
}

function LabeledSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full h-9 px-2 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none cursor-pointer box-border focus:border-primary focus:shadow-focus-ring"
      >
        <option value="">Select a university</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </label>
  );
}
