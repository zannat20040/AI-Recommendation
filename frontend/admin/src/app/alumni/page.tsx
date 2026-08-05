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
  const borderColor =
    type === "success" ? "rgba(13,148,136,.30)" : type === "pending" ? "rgba(245,158,11,.30)" : "rgba(225,29,72,.30)";
  const bgColor =
    type === "success" ? "rgba(13,148,136,.10)" : type === "pending" ? "rgba(245,158,11,.10)" : "rgba(225,29,72,.10)";
  const iconBg =
    type === "success" ? "rgba(13,148,136,.25)" : type === "pending" ? "rgba(245,158,11,.25)" : "rgba(225,29,72,.25)";
  const textColor =
    type === "success" ? "#0F766E" : type === "pending" ? "#96620A" : "#9F1239";
  return (
    <div
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "10px",
        borderRadius: "12px",
        border: `1px solid ${borderColor}`,
        padding: "14px 16px",
        background: bgColor,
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
          background: iconBg,
          color: textColor,
        }}
      >
        {type === "success" ? <IconCheck className="h-3.5 w-3.5" /> : type === "pending" ? <IconAlert className="h-3.5 w-3.5" /> : <IconX className="h-3.5 w-3.5" />}
      </span>
      <div style={{ flex: 1, color: textColor }}>
        <p style={{ fontSize: "13px", fontWeight: 700, margin: 0 }}>{title}</p>
        {detail && <p style={{ marginTop: "3px", fontSize: "12px", fontWeight: 500, opacity: 0.85 }}>{detail}</p>}
      </div>
      <button
        type="button"
        onClick={onDismiss}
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

    const statusInfo = notStored
      ? { label: isReviewed ? "Reviewed — needs outcome" : "Pending review", dot: "#F59E0B", color: "#96620A" }
      : profileDeleted
        ? { label: "Deleted", dot: "#E11D48", color: "#C51739" }
        : { label: "Stored", dot: "#10B981", color: "#0F7A5A" };

    return (
      <div key={batch.batch_id} style={{ borderBottom: "1px solid #F2F4F8" }}>
        <div
          onClick={() => setExpandedBatches((prev) => { const next = new Set(prev); if (next.has(batch.batch_id)) next.delete(batch.batch_id); else next.add(batch.batch_id); return next; })}
          style={{ display: "flex", alignItems: "center", gap: "16px", padding: "14px 20px", cursor: "pointer" }}
          className="hover:bg-[#FBFCFE]"
        >
          <div style={{ flex: "1 1 0", minWidth: 0 }}>
            <div style={{ fontSize: "14px", fontWeight: 600, color: profileDeleted ? "#8A93A3" : "#0C1730", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{info.name}</div>
            <div style={{ marginTop: "3px", fontSize: "12.5px", color: "#7D8799", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{info.course}{info.country ? ` · ${info.country}` : ""}</div>
            {hasMergeError && (
              <div style={{ marginTop: "3px", fontSize: "11.5px", fontWeight: 600, color: "#9F1239", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                AI merge failed: {batch.merge_error}
              </div>
            )}
          </div>
          <div className="sm:w-44" style={{ flex: "0 0 auto", display: "flex", alignItems: "center", gap: "7px", color: "#4A5567" }}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" style={{ transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .12s ease" }}><path d="m9 18 6-6-6-6"></path></svg>
            <span className="hidden sm:inline" style={{ fontSize: "12.5px" }}>{batch.documents.length === 1 ? "1 file" : `${batch.documents.length} files`}</span>
            {failedCount > 0 && (
              <span className="hidden sm:inline" style={{ fontSize: "10.5px", fontWeight: 700, color: "#E11D48", background: "rgba(225,29,72,.1)", borderRadius: "999px", padding: "1px 7px", whiteSpace: "nowrap" }}>
                {failedCount} failed
              </span>
            )}
          </div>
          <div style={{ width: "104px", flex: "0 0 auto" }}>
            <span style={{ display: "inline-flex", alignItems: "center", gap: "7px", fontSize: "12.5px", fontWeight: 600, color: statusInfo.color }}>
              <span style={{ width: "6px", height: "6px", borderRadius: "999px", flex: "0 0 auto", background: statusInfo.dot }} />
              {statusInfo.label}
            </span>
          </div>
          <div style={{ width: "220px", flex: "0 0 auto", display: "flex", justifyContent: "flex-end", gap: "6px" }}>
            {notStored && (
              <button type="button" onClick={(e) => { e.stopPropagation(); setReviewing(batch); }}
                style={{ height: "30px", padding: "0 12px", borderRadius: "6px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, cursor: "pointer" }}
                className="hover:bg-[#17356E]"
              >{isReviewed ? "Map outcome" : "Review"}</button>
            )}
            {hasMergeError && (
              <button type="button" title="Retry merge"
                onClick={(e) => { e.stopPropagation(); void remergeBatch(batch); }}
                style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid rgba(245,158,11,.4)", background: "rgba(245,158,11,.12)", color: "#96620A", cursor: "pointer" }}
                className="hover:bg-[rgba(245,158,11,.2)]"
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
              style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #D6E0F3", background: "#EEF3FC", color: "#17356E", cursor: isAdding ? "not-allowed" : "pointer", opacity: isAdding ? 0.6 : 1 }}
              className="hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
            >
              {isAdding ? (
                <span style={{ display: "inline-block", width: "13px", height: "13px", border: "2px solid currentColor", borderTopColor: "transparent", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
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
                style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #F5D3DA", background: "#FEF3F5", color: "#D6224A", cursor: "pointer" }}
                className="hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
              >
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path></svg>
              </button>
            )}
          </div>
        </div>
        {isOpen && (
          <div style={{ padding: "4px 20px 18px", display: "flex", flexWrap: "wrap", gap: "26px", animation: "fin .16s ease-out" }}>
            <div style={{ flex: "1 1 380px", minWidth: 0, display: "flex", flexDirection: "column", borderTop: "1px solid #F2F4F8" }}>
              {batch.documents.map((doc) => {
                const isNewDoc = newDocIds.has(doc.upload_id);
                return (
                  <div key={doc.upload_id} style={{ display: "flex", alignItems: "center", gap: "10px", padding: "8px 0", borderBottom: "1px solid #F6F8FB" }}>
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#C0C6D2" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" style={{ flex: "0 0 auto" }}><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"></path><path d="M14 2v6h6"></path></svg>
                    <span style={{ flex: 1, minWidth: 0, fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#4A5567", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{doc.original_filename}</span>
                    {isNewDoc && <span style={{ fontSize: "11px", color: "#96620A", fontWeight: 500 }}>amended</span>}
                    {doc.extraction_error && <span style={{ fontSize: "11px", color: "#E11D48" }}>{friendlyExtractionError(doc.extraction_error)}</span>}
                  </div>
                );
              })}
            </div>
            <div className="w-auto md:min-w[200px]" style={{ flex: "240px", minWidth: "200px", borderTop: "1px solid #F2F4F8", paddingTop: "8px" }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "12px", padding: "6px 0" }}><span style={{ fontSize: "12px", color: "#7D8799" }}>Intake</span><span style={{ fontSize: "12px", color: "#101B33" }}>{batch.existing_outcome?.intake || "Not set"}</span></div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "12px", padding: "6px 0" }}><span style={{ fontSize: "12px", color: "#7D8799" }}>PII stripped</span><span style={{ fontFamily: "var(--font-mono)", fontSize: "12px", color: "#101B33" }}>{totalPii} spans</span></div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "12px", padding: "6px 0" }}><span style={{ fontSize: "12px", color: "#7D8799" }}>Batch id</span><span style={{ fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#9AA3B2" }}>{batch.batch_id}</span></div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "12px", padding: "6px 0" }}><span style={{ fontSize: "12px", color: "#7D8799" }}>Uploaded</span><span style={{ fontSize: "12px", color: "#101B33" }}>{batch.stored_at ? new Date(batch.stored_at).toLocaleDateString() : "—"}</span></div>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      style={{
        width: "100%",
        maxWidth: "1120px",
        margin: "0 auto",
        padding: "clamp(22px, 3vw, 36px) clamp(16px, 3vw, 32px) 90px",
        display: "flex",
        flexDirection: "column",
        gap: "22px",
      }}
    >
      {/* Header */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "flex-end", justifyContent: "space-between", gap: "16px" }}>
        <div style={{ minWidth: "260px" }}>
          <h1 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "clamp(23px, 3vw, 28px)", fontWeight: 700, letterSpacing: "-0.035em", color: "#0C1730", lineHeight: 1.15 }}>Alumni pipeline</h1>
          <p style={{ margin: "6px 0 0", fontSize: "13.5px", color: "#6B7688", maxWidth: "58ch", textWrap: "pretty" }}>
            One batch per student. Files are PII-stripped before extraction; raw documents are never stored.
          </p>
        </div>
      </div>

      {/* Drop zone */}
      <label
        style={{
          display: "flex",
          alignItems: "center",
          gap: "12px",
          border: "1px dashed #D6DEEF",
          borderRadius: "10px",
          padding: "13px 16px",
          background: "#fff",
          cursor: uploading ? "not-allowed" : "pointer",
          opacity: uploading ? 0.6 : 1,
          transition: "border-color .12s ease, background .12s ease",
        }}
        className="hover:border-[#17356E] hover:bg-[#F7F9FF]"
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
          style={{ display: "none" }}
        />
        {uploading ? (
          <>
            <span style={{ display: "inline-block", width: "16px", height: "16px", flex: "0 0 auto", border: "2px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
            <span style={{ fontSize: "13px", fontWeight: 600, color: "#17356E" }}>Uploading and extracting…</span>
          </>
        ) : (
          <>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#7D8799" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" style={{ flex: "0 0 auto" }}><path d="M12 16V4"></path><path d="m7 9 5-5 5 5"></path><path d="M20 16v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3"></path></svg>
            <span style={{ fontSize: "13px", color: "#4A5567" }}>
              Drop all of one student&apos;s files here, or <span style={{ color: "#17356E", fontWeight: 600 }}>browse</span>
            </span>
          </>
        )}
        <span style={{ marginLeft: "auto", fontFamily: "var(--font-mono)", fontSize: "11px", color: "#9AA3B2" }}>pdf · txt · docx</span>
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
        <div style={{ borderRadius: "10px", border: "1px solid rgba(13,148,136,.30)", background: "rgba(13,148,136,.10)", padding: "16px" }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px", marginBottom: "8px" }}>
            <span style={{ borderRadius: "999px", padding: "3px 9px", fontSize: "11px", fontWeight: 600, color: "#0D9488", background: "rgba(13,148,136,.15)", whiteSpace: "nowrap" }}>stored</span>
            <span style={{ fontFamily: "var(--font-mono)", fontSize: "12px", color: "#6B7688" }}>{stored.alumni_id}</span>
            {!stored.embedding_synced && (
              <span style={{ borderRadius: "999px", padding: "3px 9px", fontSize: "11px", fontWeight: 600, color: "#E11D48", background: "rgba(225,29,72,.12)", whiteSpace: "nowrap" }}>embedding failed — orphaned, retry later</span>
            )}
          </div>
          <p style={{ fontSize: "13px", fontWeight: 600, color: "#0F766E", margin: 0 }}>{stored.enrolled_course}, {stored.intake} — full profile in Postgres; only the id + story embedding went to Pinecone.</p>
          <p style={{ marginTop: "8px", fontSize: "13px", fontStyle: "italic", color: "#6B7688" }}>{stored.success_story}</p>
        </div>
      )}

      {/* Tabs + search */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "18px", borderBottom: "1px solid #E4E7EF" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "18px" }}>
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => { setTab(t.key); setPage(1); }}
              style={{
                border: 0,
                background: "transparent",
                padding: "0 0 11px",
                fontFamily: "var(--font-sans)",
                fontSize: "13px",
                fontWeight: tab === t.key ? 600 : 500,
                color: tab === t.key ? "#0C1730" : "#7D8799",
                cursor: "pointer",
                boxShadow: tab === t.key ? "inset 0 -2px 0 #17356E" : "none",
              }}
              className="hover:text-[#101B33]"
            >
              {t.label}{" "}
              <span style={{ color: "#A7AEBC", fontWeight: 500 }}>{t.count}</span>
            </button>
          ))}
        </div>
        <div style={{ marginLeft: "auto", paddingBottom: "7px", position: "relative", minWidth: "200px" }}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" style={{ position: "absolute", left: 0, top: "8px" }}><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
          <input
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder="Search batches"
            style={{
              width: "100%",
              height: "26px",
              border: 0,
              borderBottom: "1px solid transparent",
              background: "transparent",
              padding: "0 0 0 22px",
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "#101B33",
              outline: "none",
            }}
            className="focus:border-b-[#E4E7EF]"
          />
        </div>
      </div>

      {/* Pending batches card */}
      {(tab === "all" || tab === "pending") && (
        <div style={{ minWidth: 0, background: "#fff", border: "1px solid #EADFC4", borderRadius: "12px" }}>
          <div style={{ padding: "15px 20px 13px", borderBottom: "1px solid #EEF0F5" }}>
            <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, letterSpacing: "-0.02em", color: "#0C1730" }}>Awaiting review</div>
            <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799", maxWidth: "76ch", textWrap: "pretty" }}>Confirm an outcome for these batches, or discard them.</div>
          </div>
          {pending === null ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <span style={{ display: "inline-block", width: "32px", height: "32px", border: "3px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
            </div>
          ) : pendingFiltered.length === 0 ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>Nothing pending — every batch has been reviewed</div>
              <div style={{ marginTop: "5px", fontSize: "12.5px", color: "#7D8799" }}>Upload a new student&apos;s documents to get started.</div>
            </div>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <div style={{ minWidth: "420px" }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: "16px",
                    padding: "10px 20px",
                    borderBottom: "1px solid #EEF0F5",
                    background: "#FBFCFE",
                  }}
                >
                  <span style={{ flex: "1 1 0", minWidth: 0, fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Batch</span>
                  <span className="hidden sm:block sm:w-44" style={{ flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Files</span>
                  <span style={{ width: "104px", flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Status</span>
                  <span style={{ width: "220px", flex: "0 0 auto" }} />
                </div>
                {pendingFiltered.map((batch) => renderBatchRow(batch))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Stored batches card */}
      {(tab === "all" || tab === "stored" || tab === "deleted") && (
        <div style={{ minWidth: 0, background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px" }}>
          <div style={{ padding: "15px 20px 13px", borderBottom: "1px solid #EEF0F5" }}>
            <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, letterSpacing: "-0.02em", color: "#0C1730" }}>Recently stored</div>
            <div style={{ marginTop: "4px", fontSize: "12.5px", color: "#7D8799", maxWidth: "76ch", textWrap: "pretty" }}>A document found after storage can be added to its batch — that reopens it for review and amends the existing record instead of creating a duplicate. If the profile was deleted, confirming an outcome creates a new record.</div>
          </div>
          {pending === null || recentlyStored === null ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <span style={{ display: "inline-block", width: "32px", height: "32px", border: "3px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
            </div>
          ) : storedFiltered.length === 0 ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>No batches match this filter</div>
              <div style={{ marginTop: "5px", fontSize: "12.5px", color: "#7D8799" }}>Try another tab or clear the search.</div>
            </div>
          ) : (
            <>
              <div style={{ overflowX: "auto" }}>
                <div style={{ minWidth: "420px" }}>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "16px",
                      padding: "10px 20px",
                      borderBottom: "1px solid #EEF0F5",
                      background: "#FBFCFE",
                    }}
                  >
                    <span style={{ flex: "1 1 0", minWidth: 0, fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Batch</span>
                    <span className="hidden sm:block sm:w-44" style={{ flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Files</span>
                    <span style={{ width: "104px", flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Status</span>
                    <span style={{ width: "220px", flex: "0 0 auto" }} />
                  </div>
                  {paginated.map((batch) => renderBatchRow(batch))}
                </div>
              </div>
              {storedFiltered.length > 0 && (
                <div
                  style={{
                    position: "fixed",
                    left: narrow ? "70px" : "250px",
                    right: 0,
                    bottom: 0,
                    zIndex: 15,
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "center",
                    gap: "12px",
                    padding: "12px clamp(16px, 3vw, 32px)",
                    background: "rgba(255,255,255,0.92)",
                    backdropFilter: "blur(10px)",
                    borderTop: "1px solid #E4E7EF",
                  }}
                >
                  <span style={{ fontSize: "12.5px", color: "#7D8799" }}>
                    Showing {Math.min((currentPage - 1) * PER_PAGE + 1, storedFiltered.length)}–{Math.min(currentPage * PER_PAGE, storedFiltered.length)} of {storedFiltered.length} batches
                  </span>
                  <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: "6px" }}>
                    <button
                      type="button" title="Previous" disabled={currentPage <= 1}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: currentPage > 1 ? "#4A5567" : "#C7CDD9", cursor: currentPage > 1 ? "pointer" : "not-allowed" }}
                      className="hover:bg-[#F1F3F8]"
                    >
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
                    </button>
                    {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
                      <button key={n} type="button" onClick={() => setPage(n)}
                        style={{ minWidth: "30px", height: "30px", padding: "0 9px", borderRadius: "6px", border: `1px solid ${n === currentPage ? "#0F2450" : "#E4E7EF"}`, background: n === currentPage ? "#0F2450" : "#fff", color: n === currentPage ? "#fff" : "#4A5567", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer" }}
                        className="hover:brightness-[.97]"
                      >{n}</button>
                    ))}
                    <button
                      type="button" title="Next" disabled={currentPage >= totalPages}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                      style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: currentPage < totalPages ? "#4A5567" : "#C7CDD9", cursor: currentPage < totalPages ? "pointer" : "not-allowed" }}
                      className="hover:bg-[#F1F3F8]"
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
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px" }}>
          <div style={{ padding: "48px 20px", textAlign: "center" }}>
            <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>No batches match this filter</div>
            <div style={{ marginTop: "5px", fontSize: "12.5px", color: "#7D8799" }}>Try another tab or clear the search.</div>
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
      style={{
        display: "inline-flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: "4px",
        fontSize: "10.5px",
        fontWeight: 500,
        color: source.conflicting ? "#96620A" : "#17356E", // amber (conflicting) vs. design-tokens.md's --color-primary navy (agreeing)
        fontFamily: "var(--font-mono)",
        maxWidth: "100%",
      }}
    >
      {source.conflicting && <span style={{ width: "5px", height: "5px", borderRadius: "999px", background: "#F59E0B", flexShrink: 0 }} />}
      {source.sources.map((s, i) => (
        <span key={s.upload_id} style={{ wordBreak: "break-word" }}>{s.original_filename}{i < source.sources.length - 1 ? ", " : ""}</span>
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
    <div
      style={{
        gridColumn: "1 / -1",
        display: "flex",
        flexDirection: "column",
        gap: "10px",
        padding: "12px",
        border: "1px solid #E4E7EF",
        borderRadius: "10px",
        background: "#FBFCFE",
      }}
    >
      <span style={{ fontSize: "10.5px", fontWeight: 700, letterSpacing: "0.06em", textTransform: "uppercase", color: "#9AA3B2" }}>
        {label}
      </span>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: "12px" }}>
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
    <label style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "8px", minWidth: 0, cursor: "pointer", fontSize: "13px", color: "#101B33" }}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} style={{ width: "16px", height: "16px", accentColor: "#17356E", cursor: "pointer", flexShrink: 0 }} />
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
    <div style={{ position: "fixed", inset: 0, zIndex: 50, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(0,0,0,0.6)", backdropFilter: "blur(3px)" }} onClick={onClose}>
      <div
        style={{ background: "#fff", borderRadius: "20px", maxWidth: "640px", width: "calc(100% - 32px)", maxHeight: "90vh", overflow: "auto", padding: "28px" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "20px" }}>
          <h2 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "18px", fontWeight: 700, color: "#0C1730" }}>{step === "review" ? "Review extracted profile" : "Confirm outcome"}</h2>
          <button type="button" onClick={onClose} style={{ background: "transparent", border: 0, cursor: "pointer", color: "#6B7688", padding: "4px" }}><IconX className="h-5 w-5" /></button>
        </div>

        {failedDocs.length > 0 && (
          <div style={{ marginBottom: "16px", display: "flex", alignItems: "flex-start", gap: "8px", padding: "12px 14px", borderRadius: "10px", border: "1px solid rgba(225,29,72,.28)", background: "rgba(225,29,72,.08)", color: "#9F1239" }}>
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p style={{ margin: 0, fontSize: "12.5px", fontWeight: 600, lineHeight: 1.5 }}>
              Extraction failed for {failedDocs.map((d) => d.original_filename).join(", ")} — the file may be corrupted or password-protected. Retry the upload or enter its fields manually below.
            </p>
          </div>
        )}
        {batch.has_late_append && (
          <div style={{ marginBottom: "16px", padding: "12px 14px", borderRadius: "10px", border: "1px solid rgba(245,158,11,.30)", background: "rgba(245,158,11,.08)", color: "#96620A", fontSize: "12.5px", fontWeight: 600, lineHeight: 1.5 }}>
            These new documents could not be cross-checked against earlier documents in this batch for name redaction — please double-check the newly added document(s) before confirming.
          </div>
        )}
        {batch.merge_error && (
          <div style={{ marginBottom: "16px", padding: "12px 14px", borderRadius: "10px", border: "1px solid rgba(225,29,72,.28)", background: "rgba(225,29,72,.08)", color: "#9F1239", fontSize: "12.5px", fontWeight: 600, lineHeight: 1.5 }}>
            The AI merge failed ({batch.merge_error}) — the fields below reflect the last successful merge, or are empty if it has never succeeded. Close this and use &quot;Retry merge&quot; on the batch list, or correct the fields manually below.
          </div>
        )}
        {error && (
          <div style={{ marginBottom: "16px", padding: "10px 14px", borderRadius: "10px", border: "1px solid rgba(225,29,72,.30)", background: "rgba(225,29,72,.10)", color: "#9F1239", fontSize: "13px" }}>{error}</div>
        )}

        {step === "review" ? (
          <>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: "12px", marginBottom: "16px" }}>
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
              <div style={{ marginBottom: "16px", fontSize: "12px", color: "#96620A" }}>
                Missing: {missing.map((k) => REQUIRED_FIELD_LABELS[k]).join(", ")}
              </div>
            )}
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
              <button type="button" onClick={onClose} style={{ height: "38px", padding: "0 16px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", color: "#6B7688", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer" }}>Cancel</button>
              <button type="button" onClick={confirmReview} disabled={busy || missing.length > 0} style={{ height: "38px", padding: "0 16px", borderRadius: "7px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", opacity: busy || missing.length > 0 ? 0.5 : 1 }}>Confirm profile</button>
            </div>
          </>
        ) : (
          <>
            <div style={{ display: "flex", flexDirection: "column", gap: "14px", marginBottom: "16px" }}>
              <LabeledSelect
                label="University"
                value={outcome.master_university_id}
                onChange={(v) => setOutcome((o) => ({ ...o, master_university_id: v }))}
                options={universities.map((u) => ({ value: u.master_university_id, label: `${u.university_name} (${u.country ?? ""})` }))}
              />
              <label style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                <span style={{ fontSize: "11px", fontWeight: 600, color: "#6B7688" }}>Country</span>
                <div style={{ width: "100%", height: "36px", padding: "0 10px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#FBFCFE", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#6B7688", boxSizing: "border-box", display: "flex", alignItems: "center" }}>
                  {outcome.master_university_id
                    ? universities.find((u) => u.master_university_id === outcome.master_university_id)?.country ?? "Not on file"
                    : "— select a university —"}
                </div>
              </label>
              <LabeledInput label="Enrolled course" value={outcome.enrolled_course} onChange={(v) => setOutcome((o) => ({ ...o, enrolled_course: v }))} source={null} />
              <LabeledInput label="Intake" value={outcome.intake} onChange={(v) => setOutcome((o) => ({ ...o, intake: v }))} source={null} />
              <LabeledInput label="Degree level" value={outcome.degree_level} onChange={(v) => setOutcome((o) => ({ ...o, degree_level: v }))} source={null} />
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
              <button type="button" onClick={() => setStep("review")} style={{ height: "38px", padding: "0 16px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", color: "#6B7688", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer" }}>Back</button>
              <button
                type="button"
                onClick={confirmOutcome}
                disabled={busy || !outcome.master_university_id || !outcome.enrolled_course || !outcome.intake}
                style={{ height: "38px", padding: "0 16px", borderRadius: "7px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", opacity: busy || !outcome.master_university_id || !outcome.enrolled_course || !outcome.intake ? 0.5 : 1 }}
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
    <label style={{ display: "flex", flexDirection: "column", gap: "4px", minWidth: 0 }}>
      <span style={{ fontSize: "11px", fontWeight: 600, color: "#6B7688" }}>{label}</span>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        style={{ width: "100%", height: "36px", padding: "0 10px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", outline: "none", boxSizing: "border-box" }}
        className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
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
    <label style={{ display: "flex", flexDirection: "column", gap: "4px", minWidth: 0 }}>
      <span style={{ fontSize: "11px", fontWeight: 600, color: "#6B7688" }}>{label}</span>
      <input
        type="number"
        step={step}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        style={{ width: "100%", height: "36px", padding: "0 10px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", outline: "none", boxSizing: "border-box" }}
        className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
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
    <label style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <span style={{ fontSize: "11px", fontWeight: 600, color: "#6B7688" }}>{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        style={{ width: "100%", height: "36px", padding: "0 8px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", outline: "none", cursor: "pointer", boxSizing: "border-box" }}
        className="focus:border-[#17356E] focus:shadow-[0_0_0_3px_rgba(23,53,110,.12)]"
      >
        <option value="">Select a university</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </label>
  );
}
