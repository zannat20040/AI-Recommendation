"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type StagedBatch,
  type StoredAlumni,
  type StoredBatchPage,
  type StoredTab,
  type UniversitySummary,
} from "@/lib/api";
import { usePermissions } from "@/lib/permissions-context";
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
import { ALUMNI_PAGE_SIZE } from "@/lib/pagination";

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedBatch[] | null>(null);
  // One server-side page of stored batches (tab/search/uploader filter applied
  // by the backend) -- replaces the old fixed 20-row window filtered in the browser.
  const [storedPage, setStoredPage] = useState<StoredBatchPage | null>(null);
  const [message, setMessage] = useState<{ title: string; detail?: string; hasFailures: boolean } | null>(null);
  const [error, setError] = useState<{ title: string; detail: string } | null>(null);
  const [uploadingZips, setUploadingZips] = useState(false);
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
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [myUploadsOnly, setMyUploadsOnly] = useState(false);
  const { email: myEmail } = usePermissions();
  const [page, setPage] = useState(1);
  const [expandedBatches, setExpandedBatches] = useState<Set<string>>(new Set());
  // Matches Sidebar.tsx's own real breakpoints/widths exactly (2026-10 fix):
  // below 640 the sidebar is a toggled overlay that takes ZERO permanent
  // layout width (not the old narrow-vs-full-only assumption this used to
  // make) -- reserving left-17.5 for it there squeezed this fixed footer by
  // a phantom 70px of space nothing actually occupies anymore.
  const [sidebarOffsetClass, setSidebarOffsetClass] = useState("left-62.5");

  useEffect(() => {
    function sync() {
      const width = window.innerWidth;
      setSidebarOffsetClass(width < 640 ? "left-0" : width < 940 ? "left-17.5" : "left-62.5");
    }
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

  // The stored list the backend should return right now. "all"/"pending" show
  // the plain stored list; a stale-response guard keeps a slow earlier request
  // from overwriting a newer one.
  const storedTab: StoredTab = tab === "deleted" || tab === "needs_retry" ? tab : "stored";
  const storedQuery = {
    page,
    pageSize: ALUMNI_PAGE_SIZE,
    tab: storedTab,
    search: debouncedSearch,
    uploadedByEmail: myUploadsOnly ? (myEmail ?? undefined) : undefined,
  };
  const storedQueryRef = useRef(storedQuery);
  storedQueryRef.current = storedQuery;
  const storedRequestId = useRef(0);

  const loadStored = useCallback(async () => {
    const requestId = ++storedRequestId.current;
    try {
      const result = await api.alumniStoredPage(storedQueryRef.current);
      if (requestId === storedRequestId.current) setStoredPage(result);
    } catch (exc) {
      if (requestId === storedRequestId.current) {
        setError({ title: "Couldn't load batches", detail: exc instanceof Error ? exc.message : String(exc) });
      }
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      setPending(await api.alumniPending());
    } catch (exc) {
      setError({ title: "Couldn't load batches", detail: exc instanceof Error ? exc.message : String(exc) });
    }
    await loadStored();
  }, [loadStored]);

  // Pending list: once on load (and after every action, via refresh()).
  useEffect(() => {
    api
      .alumniPending()
      .then(setPending)
      .catch((exc) =>
        setError({ title: "Couldn't load batches", detail: exc instanceof Error ? exc.message : String(exc) }),
      );
  }, []);

  // Stored page: refetch whenever the tab, page, (debounced) search or uploader filter changes.
  useEffect(() => {
    void loadStored();
  }, [loadStored, storedTab, page, debouncedSearch, myUploadsOnly, myEmail]);

  // Debounce the search box so we don't hit the server on every keystroke.
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search), 300);
    return () => clearTimeout(t);
  }, [search]);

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
          files.map((file, i) => api.alumniBulkUploadZip(file, attemptIds[i])),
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

  // Pending batches: always shown in full (no pagination), filtered by search
  const pendingFiltered = (pending ?? []).filter((b) => {
    if (myUploadsOnly && b.uploaded_by_email !== myEmail) return false;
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

  const storedTotal = storedPage?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(storedTotal / ALUMNI_PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const paginated = storedPage?.items ?? [];

  // Deleting/discarding the last row of the last page leaves us past the end.
  useEffect(() => {
    if (storedPage && page > totalPages) setPage(totalPages);
  }, [storedPage, page, totalPages]);

  const myPending = (pending ?? []).filter((b) => !myUploadsOnly || b.uploaded_by_email === myEmail);
  const storedCounts = storedPage?.counts ?? { stored: 0, deleted: 0, needs_retry: 0 };
  const counts = {
    all: myPending.length + storedCounts.stored,
    pending: myPending.length,
    stored: storedCounts.stored,
    deleted: storedCounts.deleted,
    needsRetry: storedCounts.needs_retry,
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
          full document folder, each ZIP becomes its own batch. No password
          field here (2026-10) -- CRM-exported documents use one fixed,
          CRM-wide password convention, applied automatically server-side
          (ALUMNI_DEFAULT_DOCUMENT_PASSWORD, app/services/alumni_intake.py's
          _resolve_password), never typed in by an admin. */}
      <UploadDropzone uploading={uploadingZips} onFilesSelected={(fileList) => void uploadZips(fileList)} />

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
        myUploadsOnly={myUploadsOnly}
        onMyUploadsOnlyChange={(value) => { setMyUploadsOnly(value); setPage(1); }}
      />

      {/* Pending batches card */}
      {(tab === "all" || tab === "pending") && (
        <PendingBatchesCard loading={pending === null} batches={pendingFiltered} renderRow={renderBatchRow} />
      )}

      {/* Stored batches card */}
      {(tab === "all" || tab === "stored" || tab === "deleted" || tab === "needs_retry") && (
        <StoredBatchesCard
          loading={pending === null || storedPage === null}
          batches={paginated}
          totalCount={storedTotal}
          renderRow={renderBatchRow}
          currentPage={currentPage}
          totalPages={totalPages}
          onPageChange={setPage}
          sidebarOffsetClass={sidebarOffsetClass}
        />
      )}

      {/* Empty state: no batches at all */}
      {pending !== null && storedPage !== null && pendingFiltered.length === 0 && storedTotal === 0 && (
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
