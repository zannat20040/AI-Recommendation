"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type StagedBatch, type StoredAlumni, type UniversitySummary } from "@/lib/api";
import {
  listPendingAttempts,
  recordAttemptSettled,
  recordAttemptStart,
  resumeUploadStatus,
  watchUploadUntilSettled,
} from "@/lib/uploadStatus";
import { Banner } from "@/components/alumni/Banner";
import { UploadDropzone } from "@/components/alumni/UploadDropzone";
import { BatchTabsAndSearch } from "@/components/alumni/BatchTabsAndSearch";
import { BatchRow } from "@/components/alumni/BatchRow";
import { PendingBatchesCard } from "@/components/alumni/PendingBatchesCard";
import { StoredBatchesCard } from "@/components/alumni/StoredBatchesCard";
import { ReviewModal } from "@/components/alumni/ReviewModal";

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedBatch[] | null>(null);
  const [recentlyStored, setRecentlyStored] = useState<StagedBatch[] | null>(null);
  const [message, setMessage] = useState<{ title: string; detail?: string; hasFailures: boolean } | null>(null);
  const [error, setError] = useState<{ title: string; detail: string } | null>(null);
  const [uploadingZips, setUploadingZips] = useState(false);
  // 2026-10: an admin password-protects documents (and/or the whole zip
  // archive) before upload for transfer safety -- one shared password
  // field, tried at every layer the upload could actually be protected at
  // (see alumniBulkUploadZip's own docstring). Session-only state, never
  // persisted; stays set across uploads on this page so it isn't retyped
  // for every batch.
  const [uploadPassword, setUploadPassword] = useState("");
  const [addingBatchIds, setAddingBatchIds] = useState<Set<string>>(new Set());
  const [resumeNotice, setResumeNotice] = useState<{ type: "success" | "error" | "pending"; title: string; detail?: string } | null>(null);
  const [reviewing, setReviewing] = useState<StagedBatch | null>(null);
  const [stored, setStored] = useState<StoredAlumni | null>(null);
  const [universities, setUniversities] = useState<UniversitySummary[]>([]);
  // Real fix (loading/error UI pass): a failed fetch used to just leave
  // `universities` empty with zero explanation -- only affects the
  // university NAME text shown for a stored batch's outcome (uniInfo()
  // below degrades to "Not set"), so this is a real but lower-severity gap
  // than the same pattern in ReviewModal.tsx (there it breaks an actual
  // control, the outcome-mapping <select>). Still worth a visible signal
  // rather than a silent wrong-looking "Not set".
  const [universitiesError, setUniversitiesError] = useState(false);

  // Tab + search + pagination state for the unified UI
  const [tab, setTab] = useState<"all" | "pending" | "stored" | "deleted" | "needs_retry">("all");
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

  const loadUniversities = useCallback(() => {
    setUniversitiesError(false);
    api
      .listUniversities()
      .then(setUniversities)
      .catch(() => {
        setUniversities([]);
        setUniversitiesError(true);
      });
  }, []);

  useEffect(() => {
    loadUniversities();
  }, [loadUniversities]);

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

  const uploadZips = useCallback(
    async (fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      const files = Array.from(fileList);
      setUploadingZips(true);
      // one attemptId PER ZIP -- each is its own independent request/batch
      const attemptIds = files.map(() => crypto.randomUUID());
      files.forEach((file, i) =>
        recordAttemptStart({
          attemptId: attemptIds[i],
          filenames: [file.name],
          kind: "bulk-zip",
          startedAt: Date.now(),
        }),
      );
      try {
        // 2026-10: the real OCR/redaction/LLM work now runs in the
        // background (app/worker.py's process_alumni_zip_upload) -- this
        // Promise.allSettled only waits on the fast upload+enqueue step
        // (a disk write), never the real processing time, so it resolves
        // in seconds regardless of how many documents are inside each zip.
        const enqueued = await Promise.allSettled(
          files.map((file, i) =>
            api.alumniBulkUploadZip(file, attemptIds[i], uploadPassword || undefined),
          ),
        );

        const enqueueFailures: { file: File; raw: string }[] = [];
        const watching: { file: File; attemptId: string }[] = [];
        enqueued.forEach((outcome, i) => {
          if (outcome.status === "fulfilled") {
            watching.push({ file: files[i], attemptId: attemptIds[i] });
          } else {
            recordAttemptSettled(attemptIds[i]);
            const raw =
              outcome.reason instanceof Error ? outcome.reason.message : String(outcome.reason);
            enqueueFailures.push({ file: files[i], raw });
          }
        });

        if (watching.length > 0) {
          setMessage({
            title: `Processing ${watching.length} ZIP${watching.length === 1 ? "" : "s"} in the background…`,
            detail:
              "This can take a few minutes for scanned documents — feel free to keep working, each batch will appear below once it's ready.",
            hasFailures: false,
          });
        }

        // Wait for every successfully-enqueued zip to actually finish --
        // same bounded-poll building block the page-load "resume" flow
        // already used, just as the PRIMARY wait now, not only the
        // after-reload fallback.
        const watched = await Promise.all(
          watching.map(async ({ file, attemptId }) => {
            const outcome = await watchUploadUntilSettled(attemptId);
            recordAttemptSettled(attemptId);
            return { file, outcome };
          }),
        );

        const succeededCount = watched.filter((w) => w.outcome.kind === "done").length;
        const stillProcessing = watched.filter((w) => w.outcome.kind === "processing");
        const hardFailures = watched.filter(
          (w) => w.outcome.kind === "failed" || w.outcome.kind === "unknown",
        );

        const parts: string[] = [];
        if (succeededCount > 0) {
          parts.push(`${succeededCount} batch${succeededCount === 1 ? "" : "es"} ready for review`);
        }
        if (stillProcessing.length > 0) {
          parts.push(
            `${stillProcessing.length} still processing (check back in a few minutes)`,
          );
        }
        const totalFailed = hardFailures.length + enqueueFailures.length;
        if (totalFailed > 0) parts.push(`${totalFailed} failed`);

        if (totalFailed === 0) {
          setMessage({ title: parts.join(", "), detail: undefined, hasFailures: false });
        } else {
          const details = [
            ...hardFailures.map(
              (w) => `${w.file.name}: ${w.outcome.kind === "failed" ? w.outcome.error : "status unclear — check Awaiting Review"}`,
            ),
            ...enqueueFailures.map(({ file, raw }) => `${file.name}: ${raw}`),
          ].join("; ");
          setError({ title: parts.join(", "), detail: details });
        }
        await refresh();
      } finally {
        setUploadingZips(false);
      }
    },
    [refresh, uploadPassword],
  );

  const addDocuments = useCallback(
    async (batch: StagedBatch, fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      setAddingBatchIds((prev) => new Set(prev).add(batch.batch_id));
      try {
        await api.alumniAddDocuments(batch.batch_id, Array.from(fileList), uploadPassword || undefined);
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
    [refresh, uploadPassword],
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

  const purgeBatch = useCallback(
    async (batch: StagedBatch) => {
      try {
        const result = await api.alumniPurgeBatch(batch.batch_id);
        setMessage({ title: "Batch permanently discarded", detail: `${result.documents_deleted} documents deleted`, hasFailures: false });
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

  const retrySync = useCallback(
    async (batch: StagedBatch) => {
      if (!batch.alumni_id) return;
      try {
        const result = await api.alumniRetrySync(batch.alumni_id);
        setMessage({
          title: result.success ? "Sync retried" : "Retry failed",
          detail: result.success ? undefined : (result.error ?? undefined),
          hasFailures: !result.success,
        });
        await refresh();
      } catch (exc) {
        setError({ title: "Retry failed", detail: exc instanceof Error ? exc.message : String(exc) });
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
    // "needs_retry" shows only rows eligible for Retry Sync -- pinecone_status
    // 'orphaned' EXCLUDING a profile currently mid-deletion (delete_initiated_at
    // set), same guard as retry_sync.py's own eligibility check.
    if (tab === "needs_retry") return b.pinecone_status === "orphaned" && !b.delete_initiated_at;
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
    needsRetry: (recentlyStored ?? []).filter(
      (b) => b.pinecone_status === "orphaned" && !b.delete_initiated_at,
    ).length,
  };

  const tabs = [
    { key: "all" as const, label: "All batches", count: counts.all },
    { key: "pending" as const, label: "Awaiting review", count: counts.pending },
    { key: "stored" as const, label: "Stored", count: counts.stored },
    { key: "deleted" as const, label: "Profile deleted", count: counts.deleted },
    ...(counts.needsRetry > 0
      ? [{ key: "needs_retry" as const, label: "Needs sync retry", count: counts.needsRetry }]
      : []),
  ];

  function renderBatchRow(batch: StagedBatch) {
    const isOpen = expandedBatches.has(batch.batch_id);
    const isAdding = addingBatchIds.has(batch.batch_id);
    return (
      <BatchRow
        key={batch.batch_id}
        batch={batch}
        isOpen={isOpen}
        onToggleOpen={() =>
          setExpandedBatches((prev) => {
            const next = new Set(prev);
            if (next.has(batch.batch_id)) next.delete(batch.batch_id);
            else next.add(batch.batch_id);
            return next;
          })
        }
        isAdding={isAdding}
        universities={universities}
        onReview={() => setReviewing(batch)}
        onRemerge={() => void remergeBatch(batch)}
        onAddDocuments={(files) => void addDocuments(batch, files)}
        onDiscard={() => void discardBatch(batch)}
        onDeleteProfile={() => void deleteProfile(batch)}
        onRetrySync={() => void retrySync(batch)}
        onPurgeBatch={() => void purgeBatch(batch)}
      />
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

      {/* Drop zone -- ZIP upload is the only path: one ZIP per student's
          full document folder, each ZIP becomes its own batch */}
      <UploadDropzone uploading={uploadingZips} onFilesSelected={(fileList) => void uploadZips(fileList)} />

      {/* 2026-10: optional, one shared password tried at every layer a zip
          upload could be protected at (archive itself + any individual
          PDF/DOCX inside it) -- a no-op if nothing is actually encrypted,
          so safe to leave filled in across uploads. */}
      <label className="flex flex-col gap-1 max-w-80">
        <span className="text-[11px] font-semibold text-ink-muted">
          Document password (only if your files are password-protected)
        </span>
        <input
          type="password"
          value={uploadPassword}
          onChange={(e) => setUploadPassword(e.target.value)}
          placeholder="Leave blank if not protected"
          className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
        />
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
      {universitiesError && (
        <Banner
          type="error"
          title="Couldn't load the university list"
          detail={'Stored batches will show "Not set" for their university until this loads. Refresh the page to retry.'}
          onDismiss={() => setUniversitiesError(false)}
        />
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
          <p className="text-[13px] font-semibold text-brand-tint m-0">{stored.enrolled_course}, {stored.intake}</p>
          <p className="mt-2 text-[13px] italic text-ink-muted">{stored.success_story}</p>
        </div>
      )}

      {/* Tabs + search */}
      <BatchTabsAndSearch
        tabs={tabs}
        activeTab={tab}
        onTabChange={(key) => { setTab(key); setPage(1); }}
        search={search}
        onSearchChange={(value) => { setSearch(value); setPage(1); }}
      />

      {/* Pending batches card */}
      {(tab === "all" || tab === "pending") && (
        <PendingBatchesCard loading={pending === null} batches={pendingFiltered} renderRow={renderBatchRow} />
      )}

      {/* Stored batches card */}
      {(tab === "all" || tab === "stored" || tab === "deleted") && (
        <StoredBatchesCard
          loading={pending === null || recentlyStored === null}
          batches={paginated}
          totalCount={storedFiltered.length}
          renderRow={renderBatchRow}
          currentPage={currentPage}
          totalPages={totalPages}
          onPageChange={setPage}
          narrow={narrow}
        />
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
