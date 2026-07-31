"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  api,
  type AlumniProfile,
  type BatchDocumentStatus,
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
  IconEye,
  IconPlus,
  IconRefresh,
  IconTrash,
  IconUpload,
  IconX,
} from "@/components/icons";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

// Mirrors the backend's data-completeness gate (app/services/alumni.py's
// _missing_required_fields) so the "Confirm profile → outcome" button can
// disable itself live, with no round-trip. Reason identifiers match the
// backend's exactly — both this list and a 422's parsed reasons render
// through the same REQUIRED_FIELD_LABELS map, so the two stay in sync by
// construction rather than by convention.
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

// Display-only: translates the raw backend "file is {bytes} bytes; the
// limit is {max}" message (app/services/alumni.py's MAX_DOCUMENT_BYTES,
// 15MB) into plain language wherever a per-document extraction_error
// surfaces it. Never changes what triggered the error, only how the
// existing string is shown. Anything else passes through unchanged.
function friendlyExtractionError(raw: string): string {
  const tooLarge = raw.match(/^file is \d+ bytes; the limit is (\d+)$/);
  if (!tooLarge) return raw;
  const limitMb = Math.round(Number(tooLarge[1]) / (1024 * 1024));
  return `exceeds the ${limitMb}MB limit — compress it or split into separate files and try again.`;
}

// "pending" is only used for a resumed upload attempt still running after
// the short reload poll (see the resume effect in AlumniPage) -- success and
// error don't fit "we genuinely don't know yet, still checking".
const BANNER_STYLES = {
  success: { border: "border-brand/30 bg-brand/10", icon: "bg-brand/25 text-brand-tint", text: "text-brand-tint" },
  error: {
    border: "border-status-red/30 bg-status-red/10",
    icon: "bg-status-red/25 text-status-red-tint",
    text: "text-status-red-tint",
  },
  pending: {
    border: "border-health-amber/30 bg-health-amber/10",
    icon: "bg-health-amber/25 text-health-amber",
    text: "text-health-amber",
  },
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
  const styles = BANNER_STYLES[type];
  return (
    <div className={`flex items-start gap-3 rounded-2xl border px-4.5 py-3.5 ${styles.border}`}>
      <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${styles.icon}`}>
        {type === "success" ? (
          <IconCheck className="h-3.5 w-3.5" />
        ) : type === "pending" ? (
          <IconAlert className="h-3.5 w-3.5" />
        ) : (
          <IconX className="h-3.5 w-3.5" />
        )}
      </span>
      <div className={`flex-1 ${styles.text}`}>
        <p className="text-sm font-bold">{title}</p>
        {detail && <p className="mt-0.5 text-[13px] font-medium opacity-85">{detail}</p>}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg opacity-60 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-current"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

function CardHeader({ title, subtitle }: { title: string; subtitle?: string }) {
  return (
    <div className="border-b border-line/60 px-6.5 py-5">
      <div className="text-[16px] font-bold text-white" style={OUTFIT}>
        {title}
      </div>
      {subtitle && (
        <p className="mt-1.5 max-w-2xl text-xs font-medium leading-relaxed text-ink-muted">{subtitle}</p>
      )}
    </div>
  );
}

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedBatch[] | null>(null);
  const [recentlyStored, setRecentlyStored] = useState<StagedBatch[] | null>(null);
  // hasFailures distinguishes "the batch call succeeded but some documents
  // inside it failed extraction" from a genuinely clean success -- only
  // which banner style (and title/detail split) it renders with.
  const [message, setMessage] = useState<{ title: string; detail?: string; hasFailures: boolean } | null>(
    null,
  );
  const [error, setError] = useState<{ title: string; detail: string } | null>(null);
  const [uploading, setUploading] = useState(false);
  // Which batches currently have an add-documents request in flight -- the
  // busy/dimmed indicator BatchTable's "Add files" control was missing.
  const [addingBatchIds, setAddingBatchIds] = useState<Set<string>>(new Set());
  const [resumeNotice, setResumeNotice] = useState<
    { type: "success" | "error" | "pending"; title: string; detail?: string } | null
  >(null);
  const [reviewing, setReviewing] = useState<StagedBatch | null>(null);
  const [stored, setStored] = useState<StoredAlumni | null>(null);
  // For the "Recently stored" table's Admission details column only --
  // existing_outcome carries master_university_id, not a display name/
  // country, so this is resolved against the same real /universities data
  // the Review Modal's own university picker already uses.
  const [universities, setUniversities] = useState<UniversitySummary[]>([]);

  useEffect(() => {
    api.listUniversities().then(setUniversities).catch(() => setUniversities([]));
  }, []);

  const refresh = useCallback(async () => {
    try {
      const [pendingBatches, storedBatches] = await Promise.all([
        api.alumniPending(),
        api.alumniStored(),
      ]);
      setPending(pendingBatches);
      setRecentlyStored(storedBatches);
      setError(null);
    } catch (exc) {
      setError({
        title: "Couldn't load batches",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Resume check: an attempt only lingers in localStorage if a prior upload
  // (bulk or add-documents) never reached its own finally/catch -- i.e. the
  // tab was closed or reloaded mid-request. Tells apart "finished while the
  // page was away" from "failed" from "still running" from "can't confirm"
  // (Redis key expired or the server restarted mid-flight) instead of
  // leaving the admin to guess from silence. See lib/uploadStatus.ts.
  useEffect(() => {
    const controller = new AbortController();
    (async () => {
      for (const attempt of listPendingAttempts()) {
        const outcome = await resumeUploadStatus(attempt.attemptId, controller.signal);
        if (outcome.kind === "aborted") return;
        const label = attempt.filenames.join(", ");
        if (outcome.kind === "done") {
          recordAttemptSettled(attempt.attemptId);
          setResumeNotice({
            type: "success",
            title: "Resumed: an earlier upload completed while the page was away.",
            detail: `${label} — batch ${outcome.batchId}.`,
          });
          await refresh();
        } else if (outcome.kind === "failed") {
          recordAttemptSettled(attempt.attemptId);
          setResumeNotice({
            type: "error",
            title: "Resumed: an earlier upload failed.",
            detail: `${label} — ${outcome.error}`,
          });
        } else if (outcome.kind === "unknown") {
          recordAttemptSettled(attempt.attemptId);
          setResumeNotice({
            type: "error",
            title: "Couldn't confirm whether an earlier upload finished.",
            detail: `${label} — check the lists below before re-uploading.`,
          });
        } else {
          // still processing after the short poll -- left in localStorage,
          // the next page load tries again rather than polling forever
          setResumeNotice({
            type: "pending",
            title: "An earlier upload is still running in the background.",
            detail: `${label} — refresh again shortly.`,
          });
        }
      }
    })();
    return () => controller.abort();
  }, [refresh]);

  async function upload(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    setMessage(null);
    setError(null);
    // attempt_id is a correlation token only (never an idempotency key --
    // see api.ts's alumniBulkUpload doc comment): it just lets the resume
    // effect above look this specific attempt up if the connection drops
    // before this synchronous call's response arrives.
    const attemptId = crypto.randomUUID();
    recordAttemptStart({
      attemptId,
      filenames: [...fileList].map((f) => f.name),
      kind: "bulk",
      startedAt: Date.now(),
    });
    try {
      const result = await api.alumniBulkUpload([...fileList], attemptId);
      const failed = result.documents.filter((doc) => doc.extraction_error !== null);
      const redactions = result.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
      if (failed.length > 0) {
        setMessage({
          title: `Upload failed for ${failed.length} file${failed.length === 1 ? "" : "s"}`,
          detail:
            failed
              .map((d) => `"${d.original_filename}" ${friendlyExtractionError(d.extraction_error ?? "")}`)
              .join("; ") + " — review from a partial merge.",
          hasFailures: true,
        });
      } else {
        setMessage({
          title: `Batch ${result.batch_id} staged`,
          detail: `${result.documents.length} document(s) staged (${redactions} PII spans stripped before extraction).`,
          hasFailures: false,
        });
      }
      await refresh();
    } catch (exc) {
      setError({
        title: "Upload failed",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      recordAttemptSettled(attemptId);
      setUploading(false);
    }
  }

  async function addDocuments(batch: StagedBatch, fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setMessage(null);
    setError(null);
    setAddingBatchIds((prev) => new Set(prev).add(batch.batch_id));
    // attempt_id = batch_id here (already known before this slow call
    // starts, unlike bulk_upload) -- see checkUploadStatus's doc comment in
    // api.ts. Accepted limitation: two concurrent add-documents calls
    // against the SAME batch would share this one key; not solved here.
    recordAttemptStart({
      attemptId: batch.batch_id,
      filenames: [...fileList].map((f) => f.name),
      kind: "add",
      startedAt: Date.now(),
    });
    try {
      await api.alumniAddDocuments(batch.batch_id, [...fileList]);
      setMessage({
        title: `${fileList.length} document(s) added to batch ${batch.batch_id}.`,
        hasFailures: false,
      });
      await refresh();
    } catch (exc) {
      setError({
        title: "Couldn't add documents",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    } finally {
      recordAttemptSettled(batch.batch_id);
      setAddingBatchIds((prev) => {
        const next = new Set(prev);
        next.delete(batch.batch_id);
        return next;
      });
    }
  }

  async function discardBatch(batch: StagedBatch) {
    setMessage(null);
    setError(null);
    try {
      const result = await api.alumniDiscardBatch(batch.batch_id);
      setMessage({
        title: `Batch ${result.batch_id} discarded (${result.documents_deleted} document(s) removed).`,
        hasFailures: false,
      });
      await refresh();
    } catch (exc) {
      setError({
        title: "Couldn't discard batch",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    }
  }

  async function remergeBatch(batch: StagedBatch) {
    setMessage(null);
    setError(null);
    try {
      await api.alumniRemergeBatch(batch.batch_id);
      setMessage({ title: `Batch ${batch.batch_id}: merge retried.`, hasFailures: false });
      await refresh();
    } catch (exc) {
      setError({
        title: "Couldn't retry merge",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    }
  }

  async function deleteProfile(batch: StagedBatch) {
    if (!batch.alumni_id) return;
    setMessage(null);
    setError(null);
    try {
      const result = await api.alumniDeleteProfile(batch.alumni_id);
      setMessage({
        title:
          `Alumni profile ${result.alumni_id} deleted ` +
          `(${result.batches_unlinked} batch(es) unlinked).`,
        hasFailures: false,
      });
      setRecentlyStored((prev) => prev?.filter((b) => b.batch_id !== batch.batch_id) ?? prev);
    } catch (exc) {
      setError({
        title: "Couldn't delete profile",
        detail: exc instanceof Error ? exc.message : String(exc),
      });
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <div
          className="mb-2 text-[11px] font-bold uppercase tracking-[2px] text-brand"
          style={{ fontFamily: "var(--font-mono)" }}
        >
          Data intake
        </div>
        <h1 className="text-[30px] font-extrabold tracking-tight text-white" style={OUTFIT}>
          Alumni pipeline
        </h1>
        <p className="mt-2 max-w-2xl text-sm font-medium text-ink-muted">
          Upload a student&apos;s documents, review what we extracted, then confirm the merged profile.
        </p>
      </div>

      <section className="rounded-2xl bg-surface px-6.5 py-6">
        <div className="text-[16px] font-bold text-white" style={OUTFIT}>
          Bulk upload documents
        </div>
        <p className="mb-4.5 mt-2 max-w-3xl text-[13px] leading-relaxed text-ink-muted">
          Select ALL of one student&apos;s files at once (resume, SOP, transcripts, certificates —
          .pdf, .txt, or .docx). They&apos;re grouped into one batch and merged into a single
          review. Every file is PII-stripped deterministically before any AI pass; raw documents
          are never stored.
        </p>

        <label
          className={`flex flex-col items-center justify-center gap-2.5 rounded-2xl border-[1.5px] border-dashed border-primary/35 bg-primary/5 px-6 py-9.5 text-center hover:border-primary/55 hover:bg-primary/10 ${
            uploading ? "cursor-not-allowed opacity-60" : "cursor-pointer"
          }`}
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
          <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-primary/15 text-primary-tint">
            <IconUpload className="h-5 w-5" />
          </span>
          <span className="text-[14.5px] font-bold text-white" style={OUTFIT}>
            {uploading ? (
              "Uploading…"
            ) : (
              <>
                Drop files here, or <span className="text-primary-tint">browse</span>
              </>
            )}
          </span>
          <span className="text-xs font-medium text-ink-muted/70">.pdf, .txt, .docx</span>
        </label>
      </section>

      {resumeNotice && (
        <Banner
          type={resumeNotice.type}
          title={resumeNotice.title}
          detail={resumeNotice.detail}
          onDismiss={() => setResumeNotice(null)}
        />
      )}
      {message && (
        <Banner
          type={message.hasFailures ? "error" : "success"}
          title={message.title}
          detail={message.detail}
          onDismiss={() => setMessage(null)}
        />
      )}
      {error && (
        <Banner type="error" title={error.title} detail={error.detail} onDismiss={() => setError(null)} />
      )}

      {stored && (
        <div className="rounded-2xl border border-brand/30 bg-brand/10 p-5">
          <div className="mb-2 flex flex-wrap items-center gap-2.5">
            <span className="rounded-full border border-brand/30 bg-brand/15 px-2.5 py-1 text-[11px] font-bold text-brand">
              stored
            </span>
            <span className="font-mono text-xs text-ink-muted">{stored.alumni_id}</span>
            {!stored.embedding_synced && (
              <span className="rounded-full border border-status-red/30 bg-status-red/15 px-2.5 py-1 text-[11px] font-bold text-status-red">
                embedding failed — orphaned, retry later
              </span>
            )}
          </div>
          <p className="text-sm font-semibold text-brand-tint">
            {stored.enrolled_course}, {stored.intake} — full profile in Postgres; only the id +
            story embedding went to Pinecone.
          </p>
          <p className="mt-2.5 text-sm italic text-ink-muted">{stored.success_story}</p>
        </div>
      )}

      <section className="rounded-2xl bg-surface overflow-hidden">
        <CardHeader title="Awaiting review / outcome" />
        {pending === null ? (
          <BatchTableSkeleton rows={3} />
        ) : pending.length === 0 ? (
          <p className="px-6.5 py-6 text-sm italic text-ink-muted/50">Nothing pending.</p>
        ) : (
          <BatchTable
            batches={pending}
            onReview={(batch) => setReviewing(batch)}
            onAddDocuments={addDocuments}
            onDiscard={discardBatch}
            onRemerge={remergeBatch}
            addingBatchIds={addingBatchIds}
            showActionButton
            showAdmissionDetails={false}
            universities={universities}
          />
        )}
      </section>

      <section className="rounded-2xl bg-surface overflow-hidden">
        <CardHeader
          title="Recently stored"
          subtitle="A document discovered after storage can be added here — it reopens the batch for review (see it above once added) and amends the existing record instead of creating a duplicate, unless that record's profile has since been deleted (marked below), in which case confirming an outcome creates a new one."
        />
        {recentlyStored === null ? (
          <BatchTableSkeleton rows={2} showAdmissionDetails />
        ) : recentlyStored.length === 0 ? (
          <p className="px-6.5 py-6 text-sm italic text-ink-muted/50">Nothing stored yet.</p>
        ) : (
          <BatchTable
            batches={recentlyStored}
            onReview={() => {}}
            onAddDocuments={addDocuments}
            onDiscard={() => {}}
            onRemerge={remergeBatch}
            onDelete={deleteProfile}
            addingBatchIds={addingBatchIds}
            showActionButton={false}
            showAdmissionDetails
            universities={universities}
          />
        )}
      </section>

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

// Which documents were added later via "+ Add files" (rather than part of
// the original upload) -- ONLY meaningful when has_late_append is true, and
// even then, comparing raw created_at against the batch minimum doesn't
// work: every document within a SINGLE upload call still gets its own
// created_at a few milliseconds apart (one INSERT per row), so nearly all
// of them end up "later than the first one" despite being from the same
// original call. Instead: find the single LARGEST gap between consecutive
// timestamps -- a real, later add-documents call happens at a genuinely
// different moment (minutes/hours/days later), which dwarfs the
// millisecond-scale gaps inside one upload loop -- and treat everything
// after that gap as the added-later group.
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

function DocChip({
  doc,
  index,
  isNew,
}: {
  doc: BatchDocumentStatus;
  index: number;
  isNew: boolean;
}) {
  const cls = doc.extraction_error
    ? "border-status-red/30 bg-status-red/12 text-status-red"
    : isNew
      ? "border-health-amber/30 bg-health-amber/12 text-health-amber"
      : index % 2 === 0
        ? "border-primary/25 bg-primary/12 text-primary"
        : "border-brand/25 bg-brand/10 text-brand";
  const title = doc.extraction_error
    ? friendlyExtractionError(doc.extraction_error)
    : doc.filename_key_mismatch
      ? "filename looks like it belongs to a different student"
      : isNew
        ? "added after the initial upload"
        : undefined;
  return (
    <span
      title={title ?? doc.original_filename}
      className={`inline-block max-w-65 truncate rounded-lg border px-2.5 py-1 font-mono text-[11.5px] font-semibold align-top ${cls}`}
    >
      {doc.original_filename}
    </span>
  );
}

// Loading placeholder for BatchTable, shaped like real rows (same grid,
// same chip/pill radii) so content doesn't jump around when data arrives.
// Widths vary per row/chip so it reads as data-shaped, not a robotic
// repeat -- a subtle pulse only (docs/design-tokens.md: restraint, no
// decorative motion elsewhere in the admin panel).
function SkeletonBlock({ className = "" }: { className?: string }) {
  return <div className={`animate-pulse rounded-lg bg-ink-muted/10 ${className}`} />;
}

const SKELETON_ROW_CHIP_WIDTHS = [
  ["w-32", "w-20", "w-24"],
  ["w-24", "w-28"],
  ["w-36", "w-16", "w-20", "w-24"],
];

// Recently stored's "Admission details" column needs the extra grid track
// -- Awaiting review has no real outcome to show yet (existing_outcome is
// only ever populated once a batch has actually been stored), so that
// table keeps its original 5-column layout.
// minmax(0, Nfr), not a bare Nfr -- a bare fr track (and its grid item)
// refuses to shrink below its CONTENT's min-content width by default, so a
// single long, unbreakable chip (a long filename) or a long university
// name silently grows its column past its fair share and pushes every
// later column sideways, independently per row -- exactly the "columns
// don't line up with the header" bug this fixes. Every grid item that can
// hold long unbreakable text also needs its own min-w-0 (see the
// Documents/AdmissionDetailsCell wrappers below) since a grid ITEM's
// default min-width is also "auto", separate from the track's own sizing.
const GRID_COLS_BASE = "grid-cols-[minmax(0,1.7fr)_90px_110px_130px_minmax(0,1fr)]";
const GRID_COLS_WITH_ADMISSION =
  "grid-cols-[minmax(0,1.4fr)_80px_95px_minmax(0,1.3fr)_120px_minmax(0,1fr)]";
// Fixed px tracks + fr columns don't have anywhere to shrink TO on a narrow
// viewport -- below this width the row itself scrolls horizontally
// (overflow-x-auto on the wrapper below) instead of columns overlapping or
// getting clipped. Chosen as roughly the narrowest width every column still
// reads cleanly at, not an arbitrary round number.
const TABLE_MIN_WIDTH = "min-w-[820px]";
const TABLE_MIN_WIDTH_WITH_ADMISSION = "min-w-[960px]";

function BatchTableSkeleton({
  rows = 3,
  showAdmissionDetails = false,
}: {
  rows?: number;
  showAdmissionDetails?: boolean;
}) {
  const gridCols = showAdmissionDetails ? GRID_COLS_WITH_ADMISSION : GRID_COLS_BASE;
  const minWidth = showAdmissionDetails ? TABLE_MIN_WIDTH_WITH_ADMISSION : TABLE_MIN_WIDTH;
  return (
    <div className="overflow-x-auto" aria-busy="true" aria-label="Loading batches">
      <div className={`flex flex-col ${minWidth}`}>
        <div className={`grid ${gridCols} gap-3.5 border-b border-line/40 px-6.5 py-3 text-[10.5px] font-bold uppercase tracking-wide text-ink-muted/50`}>
          <span>Documents</span>
          <span>PII stripped</span>
          <span>Extraction</span>
          {showAdmissionDetails && <span>Admission details</span>}
          <span>Status</span>
          <span className="text-right">Action</span>
        </div>
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className={`px-6.5 py-4.5 ${i < rows - 1 ? "border-b border-line/30" : ""}`}>
            <div className={`grid ${gridCols} items-start gap-3.5`}>
              <div className="flex flex-wrap gap-1.5">
                {SKELETON_ROW_CHIP_WIDTHS[i % SKELETON_ROW_CHIP_WIDTHS.length].map((w, j) => (
                  <SkeletonBlock key={j} className={`h-6 ${w}`} />
                ))}
              </div>
              <SkeletonBlock className="h-4 w-14" />
              <SkeletonBlock className="h-4 w-20" />
              {showAdmissionDetails && (
                <div className="flex flex-col gap-1.5">
                  <SkeletonBlock className="h-4 w-28" />
                  <SkeletonBlock className="h-3.5 w-20" />
                  <SkeletonBlock className="h-3.5 w-16" />
                </div>
              )}
              <SkeletonBlock className="h-6 w-24 rounded-full" />
              <div className="flex justify-end gap-1.5">
                <SkeletonBlock className="h-8 w-20 rounded-full" />
                <SkeletonBlock className="h-8 w-8 rounded-full" />
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// The three real, stored-outcome fields (docs/roadmap.md alumni Review
// Modal already shows/edits these same columns) -- master_university_id
// resolved against the /universities list since existing_outcome only
// carries the id, not a display name/country. null/not-found is shown
// plainly ("Not set") rather than a blank line, per spec -- covers both a
// genuinely never-set outcome (existing_outcome itself null, e.g. a
// stored batch whose alumni profile was later hard-deleted) and a real
// outcome whose university isn't in the fetched list for some reason.
function AdmissionDetailsCell({
  batch,
  universities,
}: {
  batch: StagedBatch;
  universities: UniversitySummary[];
}) {
  const outcome = batch.existing_outcome;
  const university = outcome
    ? universities.find((u) => u.master_university_id === outcome.master_university_id)
    : undefined;
  const universityLine = university
    ? `${university.university_name} (${university.country ?? "Not set"})`
    : "Not set";
  const courseLine = outcome?.enrolled_course || "Not set";
  const intakeLine = outcome?.intake || "Not set";
  return (
    <div className="flex min-w-0 flex-col gap-0.5 pt-0.5 text-[12.5px] leading-snug">
      <span className="font-semibold text-ink">{universityLine}</span>
      <span className="text-ink-muted">{courseLine}</span>
      <span className="text-ink-muted">{intakeLine}</span>
    </div>
  );
}

function BatchTable({
  batches,
  onReview,
  onAddDocuments,
  onDiscard,
  onRemerge,
  onDelete,
  addingBatchIds,
  showActionButton,
  showAdmissionDetails,
  universities,
}: {
  batches: StagedBatch[];
  onReview: (batch: StagedBatch) => void;
  onAddDocuments: (batch: StagedBatch, fileList: FileList | null) => void;
  onDiscard: (batch: StagedBatch) => void;
  onRemerge: (batch: StagedBatch) => void;
  onDelete?: (batch: StagedBatch) => void;
  addingBatchIds: Set<string>;
  showActionButton: boolean;
  showAdmissionDetails: boolean;
  universities: UniversitySummary[];
}) {
  const gridCols = showAdmissionDetails ? GRID_COLS_WITH_ADMISSION : GRID_COLS_BASE;
  const minWidth = showAdmissionDetails ? TABLE_MIN_WIDTH_WITH_ADMISSION : TABLE_MIN_WIDTH;
  return (
    <div className="overflow-x-auto">
    <div className={`flex flex-col ${minWidth}`}>
      <div className={`grid ${gridCols} gap-3.5 border-b border-line/40 px-6.5 py-3 text-[10.5px] font-bold uppercase tracking-wide text-ink-muted/50`}>
        <span>Documents</span>
        <span>PII stripped</span>
        <span>Extraction</span>
        {showAdmissionDetails && <span>Admission details</span>}
        <span>Status</span>
        <span className="text-right">Action</span>
      </div>
      {batches.map((batch, i) => {
        const totalPii = batch.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
        const failedCount = batch.documents.filter((doc) => doc.extraction_error !== null).length;
        const profileDeleted = !showActionButton && batch.review_status === "stored" && !batch.alumni_id;
        const newDocIds = newlyAddedDocIds(batch);
        const isAdding = addingBatchIds.has(batch.batch_id);
        return (
          <div
            key={batch.batch_id}
            className={`px-6.5 py-4.5 ${i < batches.length - 1 ? "border-b border-line/30" : ""}`}
          >
            <div className={`grid ${gridCols} items-start gap-3.5`}>
              <div className="min-w-0">
                <div className="flex flex-wrap gap-1.5">
                  {batch.documents.map((doc, docIndex) => (
                    <DocChip
                      key={doc.upload_id}
                      doc={doc}
                      index={docIndex}
                      isNew={newDocIds.has(doc.upload_id)}
                    />
                  ))}
                </div>
                {batch.merge_error && (
                  <div className="mt-1.5 text-[11px] font-semibold text-status-red-tint">
                    AI merge failed: {batch.merge_error}
                  </div>
                )}
              </div>
              <span className="pt-1 text-xs font-semibold text-ink-muted">{totalPii} spans</span>
              <span className="flex items-center gap-1.5 pt-1 text-[11.5px] font-bold text-brand">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
                {failedCount === 0 ? (
                  `${batch.documents.length} extracted`
                ) : (
                  <span className="text-status-red">
                    {failedCount}/{batch.documents.length} failed
                  </span>
                )}
              </span>
              {showAdmissionDetails && (
                <AdmissionDetailsCell batch={batch} universities={universities} />
              )}
              <div className="pt-0.5">
                {showActionButton ? (
                  <span className="inline-flex w-fit items-center whitespace-nowrap rounded-full border border-health-amber/35 bg-health-amber/14 px-2.5 py-1 text-[11px] font-bold text-health-amber">
                    {batch.review_status}
                  </span>
                ) : profileDeleted ? (
                  <span className="flex items-center gap-1.5 whitespace-nowrap text-[11.5px] font-bold text-status-red">
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-status-red" />
                    profile deleted
                  </span>
                ) : (
                  <span className="flex items-center gap-1.5 whitespace-nowrap text-[11.5px] font-bold text-brand">
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
                    {batch.review_status}
                  </span>
                )}
              </div>
              <div className="flex flex-col items-end gap-2">
                <div className="flex flex-wrap justify-end gap-1.5">
                  {showActionButton && (
                    <button
                      type="button"
                      onClick={() => onReview(batch)}
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-full bg-primary px-4 py-2 text-xs font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary"
                    >
                      <IconEye className="h-3.5 w-3.5" />
                      {batch.review_status === "reviewed" ? "Map outcome" : "Review"}
                    </button>
                  )}
                  {showActionButton && !batch.stored_at && (
                    <button
                      type="button"
                      onClick={() =>
                        confirmAction({
                          description:
                            `Discard batch ${batch.batch_id}? This permanently deletes ${batch.documents.length} ` +
                            "document(s) and cannot be undone.",
                          confirmLabel: "Discard",
                          onConfirm: () => onDiscard(batch),
                        })
                      }
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-full border border-status-red/40 bg-status-red/10 px-4 py-2 text-xs font-extrabold text-status-red outline-none hover:bg-status-red/20 focus-visible:ring-2 focus-visible:ring-status-red"
                    >
                      <IconTrash className="h-3.5 w-3.5" />
                      Discard
                    </button>
                  )}
                  {batch.merge_error && (
                    <button
                      type="button"
                      onClick={() => onRemerge(batch)}
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-full border border-health-amber/40 text-health-amber px-4 py-2 text-xs font-bold outline-none hover:bg-health-amber/10 focus-visible:ring-2 focus-visible:ring-health-amber"
                    >
                      <IconRefresh className="h-3.5 w-3.5" />
                      Retry merge
                    </button>
                  )}
                  {onDelete && batch.alumni_id && (
                    <button
                      type="button"
                      onClick={() =>
                        confirmAction({
                          description:
                            `Permanently delete alumni profile ${batch.alumni_id}? This hard-deletes the ` +
                            "Pinecone vector and the Postgres row and cannot be undone.",
                          confirmLabel: "Delete",
                          onConfirm: () => onDelete(batch),
                        })
                      }
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-full border border-status-red/40 bg-status-red/10 px-4 py-2 text-xs font-extrabold text-status-red outline-none hover:bg-status-red/20 focus-visible:ring-2 focus-visible:ring-status-red"
                    >
                      <IconTrash className="h-3.5 w-3.5" />
                      Delete
                    </button>
                  )}
                  <label
                    title={isAdding ? "Adding documents…" : "Add documents to this batch"}
                    className={`flex items-center gap-1.5 whitespace-nowrap rounded-full border border-primary/30 bg-primary/10 px-3.5 py-2 text-[11.5px] font-bold text-primary-tint outline-none hover:bg-primary/18 ${
                      isAdding ? "cursor-not-allowed opacity-60" : "cursor-pointer"
                    }`}
                  >
                    <IconPlus className="h-3 w-3" />
                    {isAdding ? "Adding…" : "Add files"}
                    <input
                      type="file"
                      multiple
                      accept=".pdf,.txt,.docx"
                      disabled={isAdding}
                      className="hidden"
                      onChange={(event) => {
                        // Unlike window.confirm(), a Sonner toast can't block
                        // synchronously before the native file picker opens --
                        // so the picker always opens now, and (only for an
                        // already-stored batch) the confirmation happens
                        // right after files are chosen instead of right
                        // before the dialog appears. Same end result either
                        // way: onAddDocuments only runs if confirmed.
                        const input = event.target;
                        const files = input.files;
                        const proceed = () => {
                          onAddDocuments(batch, files);
                          input.value = "";
                        };
                        if (batch.review_status === "stored") {
                          const description = batch.alumni_id
                            ? `This record is already stored as ${batch.alumni_id} — adding a ` +
                              "document reopens it for correction, not a new record. Continue?"
                            : "This batch was stored, but its linked profile was later deleted. " +
                              "Adding a document will reopen it for review, and confirming an " +
                              "outcome will create a new profile, not restore the old one. Continue?";
                          confirmAction({
                            description,
                            confirmLabel: "Continue",
                            destructive: false,
                            onConfirm: proceed,
                          });
                        } else {
                          proceed();
                        }
                      }}
                    />
                  </label>
                </div>
              </div>
            </div>
            <div className="mt-2.5 font-mono text-[11px] text-ink-muted/40">{batch.batch_id}</div>
          </div>
        );
      })}
    </div>
    </div>
  );
}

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

// Small tag rendered next to every field's label: which document(s) it came
// from, normal styling when uncontested, a warning style listing every
// conflicting source when field_sources[field].conflicting is true. Absent
// entirely when no document stated the field at all.
function FieldSourceTag({ source }: { source?: FieldSource }) {
  if (!source || source.sources.length === 0) return null;
  const filenames = source.sources.map((s) => s.original_filename).join(", ");
  if (source.conflicting) {
    return (
      <span
        title={`Sources disagree: ${filenames}`}
        className="max-w-full whitespace-normal break-words rounded-md border border-health-amber/30 bg-health-amber/12 px-1.5 py-0.5 text-[10px] font-semibold text-health-amber"
      >
        ⚠ {filenames}
      </span>
    );
  }
  return (
    <span
      title={filenames}
      className="max-w-full whitespace-normal break-words rounded-md border border-brand/25 bg-brand/10 px-1.5 py-0.5 text-[10px] font-semibold text-brand"
    >
      {filenames}
    </span>
  );
}

// A real, functional checkbox input, visually hidden -- the browser's own
// unchecked-box appearance can't be dark-themed via accent-color alone (it
// only affects the checked fill), so it renders as a stray white square.
// The visible box + checkmark are pure display, driven by the same
// checked/onChange the native input already has.
function Checkbox({
  checked,
  onChange,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <span className="relative flex h-4 w-4 shrink-0 items-center justify-center">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="absolute inset-0 h-4 w-4 cursor-pointer opacity-0"
      />
      <span
        aria-hidden="true"
        className={`flex h-4 w-4 items-center justify-center rounded border ${
          checked ? "border-primary bg-primary text-white" : "border-line bg-paper"
        }`}
      >
        {checked && <IconCheck className="h-3 w-3" />}
      </span>
    </span>
  );
}

// merged_profile/confirmed_profile are full dicts with an explicit `null` for
// every field no document stated -- a plain object spread would let that null
// clobber EMPTY_PROFILE's safe defaults (0/false), so a review submitted
// without touching every optional checkbox would 422 on the backend's
// non-nullable ConfirmedProfile fields. Coalesce field-by-field instead.
function coalesceProfile(
  ...sources: Array<Partial<AlumniProfile> | null | undefined>
): AlumniProfile {
  const result: Record<string, unknown> = { ...EMPTY_PROFILE };
  for (const source of sources) {
    if (!source) continue;
    for (const [key, value] of Object.entries(source)) {
      if (value !== null && value !== undefined) {
        result[key] = value;
      }
    }
  }
  return result as AlumniProfile;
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
  const prefill = coalesceProfile(batch.merged_profile, batch.confirmed_profile);
  const [profile, setProfile] = useState<AlumniProfile>(prefill);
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

  function set<K extends keyof AlumniProfile>(key: K, value: AlumniProfile[K]) {
    setProfile((prev) => ({ ...prev, [key]: value }));
  }

  // recomputed on every render from current form state — no round-trip
  // needed to know whether the required-field gate is satisfied yet
  const missingReasons = missingRequiredFields(profile);

  async function confirmReview() {
    setBusy(true);
    setError(null);
    try {
      await api.alumniReview(batch.batch_id, profile);
      onReviewed();
      setStep("outcome");
    } catch (exc) {
      // fallback display only: the disabled button should normally prevent
      // this call from firing at all while missingReasons is non-empty
      if (exc instanceof ApiError && exc.reasons) {
        setError(
          `Missing: ${exc.reasons.map((r) => REQUIRED_FIELD_LABELS[r] ?? r).join(", ")}`,
        );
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
      onStored(await api.alumniOutcome(batch.batch_id, outcome));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  }

  const failedDocs = batch.documents.filter((doc) => doc.extraction_error !== null);
  const totalPii = batch.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);

  return (
    // the design system's one allowed elevated moment: the modal
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-5 backdrop-blur-[3px] sm:items-center">
      <div className="w-full max-w-160 rounded-[20px] border border-line/60 bg-surface shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-line/60 px-7 py-5.5">
          <div>
            <div className="text-[17px] font-bold text-primary-tint" style={OUTFIT}>
              {step === "review" ? "Review merged profile" : "Map accepted outcome"}
            </div>
            <p className="mt-1.5 text-xs font-medium text-ink-muted">
              {batch.documents.length} document(s), {totalPii} PII spans stripped before extraction.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap text-[13px] font-semibold text-ink-muted outline-none hover:text-white"
          >
            <IconX className="h-3.5 w-3.5" />
            close
          </button>
        </div>

        <div className="max-h-[70vh] overflow-y-auto px-7 py-5">
          {failedDocs.length > 0 && (
            <div className="mb-4 flex items-start gap-2.5 rounded-xl border border-status-red/28 bg-status-red/8 px-4 py-3.5">
              <IconAlert className="mt-0.5 h-4 w-4 shrink-0 text-status-red-tint" />
              <p className="text-xs font-semibold leading-relaxed text-status-red-tint">
                Extraction failed for {failedDocs.map((d) => d.original_filename).join(", ")} — the
                file may be corrupted or password-protected. Retry the upload or enter its fields
                manually below.
              </p>
            </div>
          )}
          {batch.has_late_append && (
            <div className="mb-4 rounded-xl border border-health-amber/30 bg-health-amber/8 px-4 py-3.5 text-xs font-semibold leading-relaxed text-health-amber">
              These new documents could not be cross-checked against earlier documents in this
              batch for name redaction — please double-check the newly added document(s) before
              confirming.
            </div>
          )}
          {batch.merge_error && (
            <div className="mb-4 rounded-xl border border-status-red/28 bg-status-red/8 px-4 py-3.5 text-xs font-semibold leading-relaxed text-status-red-tint">
              The AI merge failed ({batch.merge_error}) — the fields below reflect the last
              successful merge, or are empty if it has never succeeded. Close this and use
              &quot;Retry merge&quot; on the batch list, or correct the fields manually below.
            </div>
          )}
          {error && (
            <div className="mb-4 rounded-xl border border-status-red/28 bg-status-red/8 px-4 py-3.5 text-xs font-semibold text-status-red-tint">
              {error}
            </div>
          )}

          {step === "review" ? (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 sm:*:min-w-0">
                <LabeledInput
                  label="Previous major"
                  value={profile.alumni_previous_major ?? ""}
                  onChange={(v) => set("alumni_previous_major", v || null)}
                  source={batch.field_sources.alumni_previous_major}
                />
                <LabeledInput
                  label="Previous degree level"
                  value={profile.alumni_previous_degree_level ?? ""}
                  onChange={(v) => set("alumni_previous_degree_level", v || null)}
                  placeholder="e.g. Bachelors, Diploma, Postgraduate Certificate"
                  source={batch.field_sources.alumni_previous_degree_level}
                />
                <LabeledNumber
                  label="CGPA"
                  value={profile.alumni_cgpa}
                  step="0.01"
                  onChange={(v) => set("alumni_cgpa", v)}
                  source={batch.field_sources.alumni_cgpa}
                />
                <LabeledInput
                  label="Grade descriptor"
                  value={profile.alumni_grade_descriptor ?? ""}
                  onChange={(v) => set("alumni_grade_descriptor", v || null)}
                  placeholder="e.g. First Class Honours, Distinction"
                  source={batch.field_sources.alumni_grade_descriptor}
                />
                <LabeledNumber
                  label="Previous degree completion year"
                  value={profile.alumni_previous_degree_completion_year}
                  onChange={(v) => set("alumni_previous_degree_completion_year", v)}
                  source={batch.field_sources.alumni_previous_degree_completion_year}
                />
                <LabeledSelect
                  label="English test type"
                  value={profile.alumni_english_test_type}
                  onChange={(v) => set("alumni_english_test_type", v as AlumniProfile["alumni_english_test_type"])}
                  options={[
                    { value: "ielts", label: "IELTS" },
                    { value: "pte", label: "PTE" },
                    { value: "toefl", label: "TOEFL" },
                    { value: "other", label: "Other" },
                  ]}
                  source={batch.field_sources.alumni_english_test_type}
                />
                <LabeledNumber
                  label="English test score"
                  value={profile.alumni_english_test_score}
                  step={profile.alumni_english_test_type === "ielts" ? "0.5" : "1"}
                  onChange={(v) => set("alumni_english_test_score", v)}
                  source={batch.field_sources.alumni_english_test_score}
                />
                <LabeledInput
                  label="Nationality"
                  value={profile.alumni_nationality ?? ""}
                  onChange={(v) => set("alumni_nationality", v || null)}
                  placeholder="Country of origin / passport nationality"
                  source={batch.field_sources.alumni_nationality}
                />
                <LabeledInput
                  label="Current residence country"
                  value={profile.alumni_current_residence_country ?? ""}
                  onChange={(v) => set("alumni_current_residence_country", v || null)}
                  placeholder="Where the applicant currently lives"
                  source={batch.field_sources.alumni_current_residence_country}
                />
                <LabeledNumber
                  label="Work experience (years)"
                  value={profile.alumni_work_experience_years}
                  onChange={(v) => set("alumni_work_experience_years", v ?? 0)}
                  source={batch.field_sources.alumni_work_experience_years}
                />
                <LabeledNumber
                  label="Publications"
                  value={profile.alumni_publications_count}
                  onChange={(v) => set("alumni_publications_count", v ?? 0)}
                  source={batch.field_sources.alumni_publications_count}
                />
                <LabeledNumber
                  label="Scholarship amount (GBP)"
                  value={profile.alumni_scholarship_amount}
                  onChange={(v) => set("alumni_scholarship_amount", v ?? 0)}
                  source={batch.field_sources.alumni_scholarship_amount}
                />
              </div>
              <div className="flex flex-wrap gap-x-6 gap-y-2.5">
                <label className="flex items-center gap-2 text-[12.5px] font-semibold text-ink/90">
                  <Checkbox
                    checked={profile.alumni_moi_accepted ?? false}
                    onChange={(v) => set("alumni_moi_accepted", v)}
                  />
                  MOI accepted
                  <FieldSourceTag source={batch.field_sources.alumni_moi_accepted} />
                </label>
                <label className="flex items-center gap-2 text-[12.5px] font-semibold text-ink/90">
                  <Checkbox
                    checked={profile.alumni_english_requirement_waived ?? false}
                    onChange={(v) => set("alumni_english_requirement_waived", v)}
                  />
                  Waived — prior English-medium education
                  <FieldSourceTag source={batch.field_sources.alumni_english_requirement_waived} />
                </label>
                <label className="flex items-center gap-2 text-[12.5px] font-semibold text-ink/90">
                  <Checkbox
                    checked={profile.alumni_got_scholarship ?? false}
                    onChange={(v) => set("alumni_got_scholarship", v)}
                  />
                  Got scholarship
                  <FieldSourceTag source={batch.field_sources.alumni_got_scholarship} />
                </label>
              </div>
              <LabeledInput
                label="Originally preferred countries (comma-separated)"
                value={profile.alumni_original_pref_countries.join(", ")}
                onChange={(v) =>
                  set(
                    "alumni_original_pref_countries",
                    v.split(",").map((s) => s.trim()).filter(Boolean),
                  )
                }
                source={batch.field_sources.alumni_original_pref_countries}
              />
              <LabeledInput
                label="Visa rejection history (countries, comma-separated)"
                value={profile.alumni_visa_rejection_history.join(", ")}
                onChange={(v) =>
                  set(
                    "alumni_visa_rejection_history",
                    v.split(",").map((s) => s.trim()).filter(Boolean),
                  )
                }
                source={batch.field_sources.alumni_visa_rejection_history}
              />
              <LabeledInput
                label="Originally preferred subjects (comma-separated)"
                value={profile.alumni_preferred_subjects.join(", ")}
                onChange={(v) =>
                  set(
                    "alumni_preferred_subjects",
                    v.split(",").map((s) => s.trim()).filter(Boolean),
                  )
                }
                source={batch.field_sources.alumni_preferred_subjects}
              />
              <LabeledInput
                label="Originally preferred intakes (comma-separated)"
                value={profile.alumni_preferred_intakes.join(", ")}
                onChange={(v) =>
                  set(
                    "alumni_preferred_intakes",
                    v.split(",").map((s) => s.trim()).filter(Boolean),
                  )
                }
                source={batch.field_sources.alumni_preferred_intakes}
              />
            </div>
          ) : (
            <div className="space-y-4">
              <label className="block">
                <span className="mb-1.5 block text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                  Accepted university *
                </span>
                <select
                  value={outcome.master_university_id}
                  onChange={(e) =>
                    setOutcome((prev) => ({ ...prev, master_university_id: e.target.value }))
                  }
                  className="w-full box-border rounded-xl border border-line bg-paper px-3.5 py-2.5 text-[13px] text-white outline-none focus-visible:border-primary"
                >
                  <option value="">— select —</option>
                  {universities.map((u) => (
                    <option key={u.master_university_id} value={u.master_university_id}>
                      {u.university_name}
                    </option>
                  ))}
                </select>
              </label>
              <div>
                <span className="mb-1.5 block text-[11px] font-bold uppercase tracking-wide text-ink-muted">
                  Country
                </span>
                <div className="w-full rounded-xl border border-line bg-paper px-3.5 py-2.5 text-[13px] text-ink-muted">
                  {outcome.master_university_id
                    ? universities.find(
                        (u) => u.master_university_id === outcome.master_university_id,
                      )?.country ?? "Not on file"
                    : "— select a university —"}
                </div>
              </div>
              <LabeledInput
                label="Enrolled course *"
                value={outcome.enrolled_course}
                onChange={(v) => setOutcome((prev) => ({ ...prev, enrolled_course: v }))}
              />
              <div className="grid grid-cols-2 gap-4">
                <LabeledInput
                  label="Intake *"
                  value={outcome.intake}
                  onChange={(v) => setOutcome((prev) => ({ ...prev, intake: v }))}
                />
                <LabeledInput
                  label="Degree level *"
                  value={outcome.degree_level}
                  onChange={(v) => setOutcome((prev) => ({ ...prev, degree_level: v }))}
                />
              </div>
              <p className="text-xs font-medium leading-relaxed text-ink-muted">
                Confirming writes the full profile to Postgres, generates the anonymized success
                story from the confirmed profile (never from the documents), and sends only the id
                + story embedding to Pinecone.
                {batch.alumni_id && " This amends the existing record rather than creating a new one."}
              </p>
            </div>
          )}
        </div>

        <div className="border-t border-line/60 px-7 py-5">
          {step === "review" ? (
            <>
              {missingReasons.length > 0 && (
                <p className="mb-3 flex items-center gap-1.5 text-xs font-bold text-health-amber">
                  <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-health-amber" />
                  Missing: {missingReasons.map((r) => REQUIRED_FIELD_LABELS[r] ?? r).join(", ")}
                </p>
              )}
              <button
                type="button"
                disabled={busy || missingReasons.length > 0}
                onClick={() => void confirmReview()}
                className="w-full rounded-xl bg-primary py-3 text-sm font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary"
              >
                {busy ? "Saving…" : "Confirm profile → outcome"}
              </button>
            </>
          ) : (
            <button
              type="button"
              disabled={
                busy ||
                !outcome.master_university_id ||
                !outcome.enrolled_course ||
                !outcome.intake
              }
              onClick={() => void confirmOutcome()}
              className="w-full rounded-xl bg-primary py-3 text-sm font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary"
            >
              {busy ? "Storing…" : batch.alumni_id ? "Confirm outcome & amend" : "Confirm outcome & store"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function LabeledInput({
  label,
  value,
  onChange,
  placeholder,
  source,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  source?: FieldSource;
}) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="flex flex-wrap items-center gap-1.5 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
        {label}
        <FieldSourceTag source={source} />
      </span>
      <input
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className="w-full box-border rounded-xl border border-line bg-paper px-3.5 py-2.5 text-[13px] text-white outline-none placeholder:text-ink-muted/40 focus-visible:border-primary"
      />
    </label>
  );
}

function LabeledNumber({
  label,
  value,
  onChange,
  step,
  source,
}: {
  label: string;
  value: number | null;
  onChange: (value: number | null) => void;
  step?: string;
  source?: FieldSource;
}) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="flex flex-wrap items-center gap-1.5 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
        {label}
        <FieldSourceTag source={source} />
      </span>
      <input
        type="number"
        step={step}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="w-full box-border rounded-xl border border-line bg-paper px-3.5 py-2.5 text-[13px] text-white outline-none focus-visible:border-primary"
      />
    </label>
  );
}

function LabeledSelect({
  label,
  value,
  onChange,
  options,
  source,
}: {
  label: string;
  value: string | null;
  onChange: (value: string | null) => void;
  options: { value: string; label: string }[];
  source?: FieldSource;
}) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="flex flex-wrap items-center gap-1.5 text-[11px] font-bold uppercase tracking-wide text-ink-muted">
        {label}
        <FieldSourceTag source={source} />
      </span>
      <select
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : e.target.value)}
        className="w-full box-border rounded-xl border border-line bg-paper px-3.5 py-2.5 text-[13px] text-white outline-none focus-visible:border-primary"
      >
        <option value="">Not stated</option>
        {options.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    </label>
  );
}
