import type { MouseEvent } from "react";
import { type StagedBatch, type UniversitySummary } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { IconRefresh } from "@/components/icons";

function friendlyExtractionError(raw: string): string {
  const tooLarge = raw.match(/^file is \d+ bytes; the limit is (\d+)$/);
  if (!tooLarge) return raw;
  const limitMb = Math.round(Number(tooLarge[1]) / (1024 * 1024));
  return `exceeds the ${limitMb}MB limit — compress it or split into separate files and try again.`;
}

// Real gap (2026-10): every not-yet-reviewed batch showed the identical
// generic "Unassigned — awaiting review" title with no way to tell two
// batches apart -- original_filename doesn't help either, since the
// student's email in it is already redacted to the literal, identical
// string "[EMAIL]" (app/services/pii.py) before it's ever stored. Seconds-
// precision upload time is the one thing that's both already available
// (created_at) and genuinely distinct per batch, even for two zips
// uploaded back to back -- lets staff match a batch to "the Nth one I just
// uploaded" without exposing any PII.
function formatUploadedAt(iso: string): string {
  return new Date(iso).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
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

// Called by BatchRow -- resolve display info for a stored batch's outcome
function uniInfo(batch: StagedBatch, universities: UniversitySummary[]) {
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
  return {
    name: `Uploaded ${formatUploadedAt(batch.created_at)}`,
    course: "Outcome not confirmed yet",
  };
}

export function BatchRow({
  batch,
  isOpen,
  onToggleOpen,
  isAdding,
  universities,
  onReview,
  onRemerge,
  onAddDocuments,
  onDiscard,
  onDeleteProfile,
  onRetrySync,
  onPurgeBatch,
}: {
  batch: StagedBatch;
  isOpen: boolean;
  onToggleOpen: () => void;
  isAdding: boolean;
  universities: UniversitySummary[];
  onReview: () => void;
  onRemerge: () => void;
  onAddDocuments: (files: FileList | null) => void;
  onDiscard: () => void;
  onDeleteProfile: () => void;
  onRetrySync: () => void;
  onPurgeBatch: () => void;
}) {
  // Real backend values (docs/schema.sql): pending_review | reviewed | stored.
  // "reviewed" means the profile step is done but the outcome isn't mapped
  // yet -- it's still awaiting action, same as pending_review.
  const notStored = batch.review_status !== "stored";
  const isReviewed = batch.review_status === "reviewed";
  const profileDeleted = batch.review_status === "stored" && !batch.alumni_id;
  const hasMergeError = !!batch.merge_error;
  // pinecone_status also reads 'orphaned' while a right-to-erasure delete is
  // mid-flight (delete_initiated_at set) -- that state must never offer a
  // retry, or it would resurrect a profile the delete is in the middle of
  // removing (app.services.retry_sync.retry_alumni_sync's own guard).
  const needsSyncRetry = batch.pinecone_status === "orphaned" && !batch.delete_initiated_at;
  const info = uniInfo(batch, universities);
  const totalPii = batch.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
  const failedCount = batch.documents.filter((doc) => doc.extraction_error !== null).length;
  const newDocIds = newlyAddedDocIds(batch);

  // Literal per-branch Tailwind classes (not a template expression) for
  // the same static-scanning reason as BANNER_CLASSES above. #C51739
  // (profile-deleted) has no matching design token, so it stays an
  // arbitrary-value class like every other one-off color in this file.
  const statusInfo = notStored
    ? { label: isReviewed ? "Reviewed — needs outcome" : "Pending review", dotClassName: "bg-health-amber", colorClassName: "text-status-amber" }
    : profileDeleted
      ? { label: "Deleted", dotClassName: "bg-status-red", colorClassName: "text-[#C51739]" }
      : { label: "Stored", dotClassName: "bg-status-green-dot", colorClassName: "text-status-green" };

  function handleAddFilesClick(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = ".pdf,.txt,.docx";
    input.onchange = () => {
      if (!input.files) return;
      if (batch.review_status === "stored") {
        confirmAction({
          description: "Adding documents reopens this batch for review and updates the existing record instead of creating a duplicate.",
          confirmLabel: "Add files",
          onConfirm: () => onAddDocuments(input.files),
        });
      } else {
        onAddDocuments(input.files);
      }
    };
    input.click();
  }

  // A not-yet-stored batch can always be discarded (confirmed first); a
  // stored batch with a linked profile deletes that profile instead. A
  // stored batch whose profile was already deleted (profileDeleted) is
  // handled separately below by handlePurgeClick -- reopening it via
  // "Add files" used to be the only way out, which resurrects every
  // alumni_staging row ever attached to this batch_id into the next merge
  // (app.services.alumni_intake._run_and_persist_merge selects the full
  // set, not just newly-added files) -- Purge gives a real way out that
  // doesn't do that.
  function handleDiscardOrDeleteClick(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    if (notStored) {
      confirmAction({
        description: `Discard batch ${batch.batch_id}? This permanently deletes ${batch.documents.length} document(s) and cannot be undone.`,
        confirmLabel: "Discard",
        onConfirm: onDiscard,
      });
    } else {
      confirmAction({
        description: `Permanently delete alumni profile ${batch.alumni_id}? This hard-deletes the Pinecone vector and the Postgres row and cannot be undone.`,
        confirmLabel: "Delete",
        onConfirm: onDeleteProfile,
      });
    }
  }

  function handlePurgeClick(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    confirmAction({
      description: `Permanently discard batch ${batch.batch_id}? Its documents were already used once, but this record is otherwise unrecoverable — this can't be undone.`,
      confirmLabel: "Permanently discard",
      onConfirm: onPurgeBatch,
    });
  }

  return (
    <li key={batch.batch_id} className="border-b border-[#F2F4F8]">
      {/* role="button"/tabIndex/onKeyDown, not a real <button> wrapper: this
          row already contains real nested <button>s (Review, Add files,
          Discard/Delete, below), and a <button> can't legally contain
          another <button>. */}
      <div
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={onToggleOpen}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggleOpen();
          }
        }}
        className="flex items-center gap-4 py-3.5 px-5 cursor-pointer hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
      >
        <div className="flex-1 min-w-0">
          <div className={`text-[14px] font-semibold whitespace-nowrap overflow-hidden text-ellipsis ${profileDeleted ? "text-[#8A93A3]" : "text-ink-strong"}`}>{info.name}</div>
          <div className="mt-0.75 text-[12.5px] text-ink-faint whitespace-nowrap overflow-hidden text-ellipsis">
            {info.course}{info.country ? ` · ${info.country}` : ""}
            {batch.uploaded_by_email && (
              <span className="ml-1.5 inline-flex items-center rounded-full bg-surface px-1.75 py-px text-[10.5px] font-semibold text-ink-nav align-middle">
                {batch.uploaded_by_email}
              </span>
            )}
          </div>
          {hasMergeError && (
            <div className="mt-0.75 text-[11.5px] font-semibold text-status-red-tint whitespace-nowrap overflow-hidden text-ellipsis">
              AI merge failed: {batch.merge_error}
            </div>
          )}
          {batch.alumnus_meets_current_requirements === false && (
            <div
              className="mt-0.75 text-[11.5px] font-semibold text-status-amber whitespace-nowrap overflow-hidden text-ellipsis"
              title="This alumnus's own stated CGPA/English score no longer clears the university's current requirement -- was true when they applied, requirements may have tightened since"
            >
              Below current requirement
            </div>
          )}
        </div>
        <div className="w-44 flex-none flex items-center gap-1.75 text-ink-nav">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className={`transition-transform duration-[.12s] ease-[ease] ${isOpen ? "rotate-90" : "rotate-0"}`}><path d="m9 18 6-6-6-6"></path></svg>
          <span className="text-[12.5px]">{batch.documents.length === 1 ? "1 file" : `${batch.documents.length} files`}</span>
          {failedCount > 0 && (
            <span className="text-[10.5px] font-bold text-status-red bg-status-red/10 rounded-full py-px px-1.75 whitespace-nowrap">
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
            <button type="button" onClick={(e) => { e.stopPropagation(); onReview(); }}
              className="h-7.5 px-3 rounded-md border-0 bg-navy-deep text-white font-sans text-[12px] font-semibold cursor-pointer hover:bg-primary"
            >{isReviewed ? "Map outcome" : "Review"}</button>
          )}
          {hasMergeError && (
            <button type="button" title="Retry merge" aria-label="Retry merge"
              onClick={(e) => { e.stopPropagation(); onRemerge(); }}
              className="grid place-items-center h-7.5 w-7.5 rounded-md border border-health-amber/40 bg-health-amber/12 text-status-amber cursor-pointer hover:bg-health-amber/20"
            >
              <IconRefresh className="h-3.5 w-3.5" />
            </button>
          )}
          {needsSyncRetry && (
            <button type="button" title="Retry sync" aria-label="Retry sync"
              onClick={(e) => { e.stopPropagation(); onRetrySync(); }}
              className="grid place-items-center h-7.5 w-7.5 rounded-md border border-status-red-line bg-status-red/10 text-status-red cursor-pointer hover:bg-status-red/20"
            >
              <IconRefresh className="h-3.5 w-3.5" />
            </button>
          )}
          <button type="button" title={isAdding ? "Adding…" : "Add files"} aria-label={isAdding ? "Adding…" : "Add files"} disabled={isAdding}
            onClick={handleAddFilesClick}
            className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-[#D6E0F3] bg-[#EEF3FC] text-primary hover:bg-[#E2EAFA] hover:border-[#BFD0EC] ${isAdding ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
          >
            {isAdding ? (
              <span className="inline-block h-3.25 w-3.25 border-2 border-current border-t-transparent rounded-full animate-[spin_0.8s_linear_infinite]" />
            ) : (
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>
            )}
          </button>
          {(notStored || batch.alumni_id) && (
            <button type="button" title={notStored ? "Discard batch" : "Delete profile"} aria-label={notStored ? "Discard batch" : "Delete profile"}
              onClick={handleDiscardOrDeleteClick}
              className="grid place-items-center h-7.5 w-7.5 rounded-md border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] cursor-pointer hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path></svg>
            </button>
          )}
          {profileDeleted && (
            <button type="button" title="Permanently discard" aria-label="Permanently discard"
              onClick={handlePurgeClick}
              className="grid place-items-center h-7.5 w-7.5 rounded-md border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] cursor-pointer hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path></svg>
            </button>
          )}
        </div>
      </div>
      {isOpen && (
        <div className="pt-1 px-5 pb-4.5 flex flex-wrap gap-6.5 animate-[fin_0.16s_ease-out]">
          {/* Bounded + internally scrollable (2026-10 real request): a
              batch with many documents used to grow this list without any
              limit, pushing the whole expanded row taller and taller and
              causing real page-level overflow instead of staying contained
              within its own card. */}
          <div className="flex-[1_1_380px] min-w-0 max-h-80 overflow-y-auto flex flex-col border-t border-[#F2F4F8]">
            {batch.documents.map((doc) => {
              const isNewDoc = newDocIds.has(doc.upload_id);
              return (
                <div key={doc.upload_id} className="flex items-center gap-2.5 py-2 border-b border-[#F6F8FB]">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#C0C6D2" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="flex-none"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"></path><path d="M14 2v6h6"></path></svg>
                  <span className="flex-1 min-w-0 font-mono text-[11.5px] text-ink-nav whitespace-nowrap overflow-hidden text-ellipsis">{doc.original_filename}</span>
                  {isNewDoc && <span className="text-[11px] text-status-amber font-medium">new</span>}
                  {doc.extraction_error && <span className="text-[11px] text-status-red">{friendlyExtractionError(doc.extraction_error)}</span>}
                </div>
              );
            })}
          </div>
          <div className="min-w-50 flex-[1_1_240px] border-t border-[#F2F4F8] pt-2">
            <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Intake</span><span className="text-[12px] text-ink">{batch.existing_outcome?.intake || "Not set"}</span></div>
            <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">PII stripped</span><span className="font-mono text-[12px] text-ink">{totalPii} spans</span></div>
            <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Batch id</span><span className="font-mono text-[11.5px] text-ink-subtle">{batch.batch_id}</span></div>
            {/* Real gap this fixes: this row used to be mislabeled "Uploaded"
                while actually showing stored_at (when the outcome was
                confirmed) -- a genuinely different event, confusing
                alongside the row title's own real "Uploaded <timestamp>"
                text. Renamed to "Stored", and the real upload info (who +
                when, created_at/uploaded_by_email) gets its own row. */}
            <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Uploaded</span><span className="text-[12px] text-ink">{new Date(batch.created_at).toLocaleDateString()}{batch.uploaded_by_email ? ` · ${batch.uploaded_by_email}` : ""}</span></div>
            <div className="flex justify-between gap-3 py-1.5"><span className="text-[12px] text-ink-faint">Stored</span><span className="text-[12px] text-ink">{batch.stored_at ? new Date(batch.stored_at).toLocaleDateString() : "—"}</span></div>
          </div>
        </div>
      )}
    </li>
  );
}
