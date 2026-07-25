"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  api,
  type AlumniProfile,
  type FieldSource,
  type StagedBatch,
  type StoredAlumni,
  type UniversitySummary,
} from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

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

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedBatch[] | null>(null);
  const [recentlyStored, setRecentlyStored] = useState<StagedBatch[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [reviewing, setReviewing] = useState<StagedBatch | null>(null);
  const [stored, setStored] = useState<StoredAlumni | null>(null);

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
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function upload(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.alumniBulkUpload([...fileList]);
      const failed = result.documents.filter((doc) => doc.extraction_error !== null);
      const redactions = result.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
      setMessage(
        `Batch ${result.batch_id}: ${result.documents.length} document(s) staged ` +
          `(${redactions} PII spans stripped before extraction)` +
          (failed.length
            ? ` — ${failed.length} failed extraction (${failed
                .map((d) => `${d.original_filename}: ${d.extraction_error}`)
                .join("; ")}); review from a partial merge`
            : ""),
      );
      await refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setUploading(false);
    }
  }

  async function addDocuments(batch: StagedBatch, fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setMessage(null);
    setError(null);
    try {
      await api.alumniAddDocuments(batch.batch_id, [...fileList]);
      setMessage(`${fileList.length} document(s) added to batch ${batch.batch_id}.`);
      await refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  async function discardBatch(batch: StagedBatch) {
    if (
      !window.confirm(
        `Discard batch ${batch.batch_id}? This permanently deletes ${batch.documents.length} ` +
          "document(s) and cannot be undone.",
      )
    ) {
      return;
    }
    setMessage(null);
    setError(null);
    try {
      const result = await api.alumniDiscardBatch(batch.batch_id);
      setMessage(
        `Batch ${result.batch_id} discarded (${result.documents_deleted} document(s) removed).`,
      );
      await refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  async function remergeBatch(batch: StagedBatch) {
    setMessage(null);
    setError(null);
    try {
      await api.alumniRemergeBatch(batch.batch_id);
      setMessage(`Batch ${batch.batch_id}: merge retried.`);
      await refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  async function deleteProfile(batch: StagedBatch) {
    if (!batch.alumni_id) return;
    if (
      !window.confirm(
        `Permanently delete alumni profile ${batch.alumni_id}? This hard-deletes the ` +
          "Pinecone vector and the Postgres row and cannot be undone.",
      )
    ) {
      return;
    }
    setMessage(null);
    setError(null);
    try {
      const result = await api.alumniDeleteProfile(batch.alumni_id);
      setMessage(
        `Alumni profile ${result.alumni_id} deleted ` +
          `(${result.batches_unlinked} batch(es) unlinked).`,
      );
      setRecentlyStored((prev) => prev?.filter((b) => b.batch_id !== batch.batch_id) ?? prev);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  return (
    <div className="space-y-4">
      <h1 className="font-display text-xl font-semibold text-primary">Alumni pipeline</h1>

      <section className="rounded-card border border-line bg-surface p-4">
        <h2 className="mb-2 text-base font-semibold">Bulk upload documents</h2>
        <p className="mb-2 text-sm text-ink-muted">
          Select ALL of one student&apos;s files at once (resume, SOP, transcripts,
          certificates — .pdf, .txt, or .docx). They&apos;re grouped into one batch and merged
          into a single review. Every file is PII-stripped deterministically before any AI
          pass; raw documents are never stored.
        </p>
        <input
          type="file"
          multiple
          accept=".pdf,.txt,.docx"
          disabled={uploading}
          onChange={(event) => {
            void upload(event.target.files);
            event.target.value = "";
          }}
          className="text-sm"
        />
        {uploading && <p className="mt-2 text-sm text-ink-muted">Uploading…</p>}
      </section>

      {message && (
        <div className="rounded-card border border-status-green-line bg-status-green-bg px-4 py-2 text-sm text-status-green">
          {message}
        </div>
      )}
      {error && (
        <div className="rounded-card border border-status-red-line bg-status-red-bg px-4 py-2 text-sm text-status-red">
          {error}
        </div>
      )}
      {stored && (
        <div className="rounded-card border border-status-green-line bg-status-green-bg p-4 text-sm">
          <div className="mb-1 flex items-center gap-2">
            <StatusBadge tone="green">stored</StatusBadge>
            <span className="font-mono text-xs">{stored.alumni_id}</span>
            {!stored.embedding_synced && (
              <StatusBadge tone="red">embedding failed — orphaned, retry later</StatusBadge>
            )}
          </div>
          <p className="text-status-green">
            {stored.enrolled_course}, {stored.intake} — full profile in Postgres; only the
            id + story embedding went to Pinecone.
          </p>
          <p className="mt-2 italic text-ink">{stored.success_story}</p>
        </div>
      )}

      <section className="rounded-card border border-line bg-surface p-4">
        <h2 className="mb-3 text-base font-semibold">Awaiting review / outcome</h2>
        {pending === null ? (
          <p className="text-sm text-ink-muted">Loading…</p>
        ) : pending.length === 0 ? (
          <p className="text-sm text-ink-muted">Nothing pending.</p>
        ) : (
          <BatchTable
            batches={pending}
            onReview={(batch) => setReviewing(batch)}
            onAddDocuments={addDocuments}
            onDiscard={discardBatch}
            onRemerge={remergeBatch}
            showActionButton
          />
        )}
      </section>

      <section className="rounded-card border border-line bg-surface p-4">
        <h2 className="mb-3 text-base font-semibold">Recently stored</h2>
        <p className="mb-2 text-xs text-ink-muted">
          A document discovered after storage can be added here — it reopens the batch for
          review (see it above once added) and amends the existing record instead of creating
          a duplicate, unless that record&apos;s profile has since been deleted (marked below),
          in which case confirming an outcome creates a new one.
        </p>
        {recentlyStored === null ? (
          <p className="text-sm text-ink-muted">Loading…</p>
        ) : recentlyStored.length === 0 ? (
          <p className="text-sm text-ink-muted">Nothing stored yet.</p>
        ) : (
          <BatchTable
            batches={recentlyStored}
            onReview={() => {}}
            onAddDocuments={addDocuments}
            onDiscard={() => {}}
            onRemerge={remergeBatch}
            onDelete={deleteProfile}
            showActionButton={false}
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

function BatchTable({
  batches,
  onReview,
  onAddDocuments,
  onDiscard,
  onRemerge,
  onDelete,
  showActionButton,
}: {
  batches: StagedBatch[];
  onReview: (batch: StagedBatch) => void;
  onAddDocuments: (batch: StagedBatch, fileList: FileList | null) => void;
  onDiscard: (batch: StagedBatch) => void;
  onRemerge: (batch: StagedBatch) => void;
  onDelete?: (batch: StagedBatch) => void;
  showActionButton: boolean;
}) {
  return (
    <table className="w-full text-left text-sm">
      <thead className="text-xs uppercase text-ink-muted">
        <tr>
          <th className="py-1 pr-3">Documents</th>
          <th className="py-1 pr-3">PII stripped</th>
          <th className="py-1 pr-3">Extraction</th>
          <th className="py-1 pr-3">Status</th>
          <th className="py-1">Action</th>
        </tr>
      </thead>
      <tbody>
        {batches.map((batch) => {
          const totalPii = batch.documents.reduce((sum, doc) => sum + doc.pii_redactions, 0);
          const failedCount = batch.documents.filter((doc) => doc.extraction_error !== null).length;
          return (
            <tr key={batch.batch_id} className="border-t border-line align-top">
              <td className="py-1.5 pr-3">
                <div className="flex flex-wrap gap-1">
                  {batch.documents.map((doc) => (
                    <StatusBadge
                      key={doc.upload_id}
                      tone={doc.extraction_error ? "red" : doc.filename_key_mismatch ? "amber" : "green"}
                    >
                      <span
                        title={
                          doc.extraction_error ??
                          (doc.filename_key_mismatch
                            ? "filename looks like it belongs to a different student"
                            : undefined)
                        }
                      >
                        {doc.original_filename}
                      </span>
                    </StatusBadge>
                  ))}
                </div>
                <div className="font-mono text-xs text-ink-muted">{batch.batch_id}</div>
                {batch.merge_error && (
                  <div className="mt-1 text-xs text-status-red">
                    AI merge failed: {batch.merge_error}
                  </div>
                )}
              </td>
              <td className="py-1.5 pr-3">{totalPii} spans</td>
              <td className="py-1.5 pr-3">
                {failedCount === 0 ? (
                  <StatusBadge tone="green">{batch.documents.length} extracted</StatusBadge>
                ) : (
                  <StatusBadge tone="red">
                    {failedCount}/{batch.documents.length} failed
                  </StatusBadge>
                )}
              </td>
              <td className="py-1.5 pr-3">
                <div className="flex items-center gap-1">
                  <StatusBadge status={batch.review_status} />
                  {batch.review_status === "stored" && !batch.alumni_id && (
                    <StatusBadge tone="amber">profile deleted</StatusBadge>
                  )}
                </div>
              </td>
              <td className="py-1.5">
                <div className="flex items-center gap-2">
                  {showActionButton && (
                    <button
                      type="button"
                      onClick={() => onReview(batch)}
                      className="rounded-badge border border-line px-2 py-1 text-xs font-medium hover:bg-surface-subtle"
                    >
                      {batch.review_status === "reviewed" ? "Map outcome" : "Review"}
                    </button>
                  )}
                  {showActionButton && !batch.alumni_id && (
                    <button
                      type="button"
                      onClick={() => onDiscard(batch)}
                      className="rounded-badge border border-status-red-line px-2 py-1 text-xs font-medium text-status-red hover:bg-status-red-bg"
                    >
                      Discard
                    </button>
                  )}
                  {batch.merge_error && (
                    <button
                      type="button"
                      onClick={() => onRemerge(batch)}
                      className="rounded-badge border border-status-amber-line px-2 py-1 text-xs font-medium text-status-amber hover:bg-status-amber-bg"
                    >
                      Retry merge
                    </button>
                  )}
                  {onDelete && batch.alumni_id && (
                    <button
                      type="button"
                      onClick={() => onDelete(batch)}
                      className="rounded-badge border border-status-red-line px-2 py-1 text-xs font-medium text-status-red hover:bg-status-red-bg"
                    >
                      Delete
                    </button>
                  )}
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.txt,.docx"
                    className="w-28 text-xs"
                    title="Add documents to this batch"
                    onClick={(event) => {
                      const confirmMessage = batch.alumni_id
                        ? `This record is already stored as ${batch.alumni_id} — adding a ` +
                          "document reopens it for correction, not a new record. Continue?"
                        : "This batch was stored, but its linked profile was later deleted. " +
                          "Adding a document will reopen it for review, and confirming an " +
                          "outcome will create a new profile, not restore the old one. Continue?";
                      if (
                        batch.review_status === "stored" &&
                        !window.confirm(confirmMessage)
                      ) {
                        event.preventDefault();
                      }
                    }}
                    onChange={(event) => {
                      onAddDocuments(batch, event.target.files);
                      event.target.value = "";
                    }}
                  />
                </div>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

const EMPTY_PROFILE: AlumniProfile = {
  alumni_previous_major: null,
  alumni_previous_degree_level: null,
  alumni_cgpa: null,
  alumni_grade_descriptor: null,
  alumni_previous_degree_completion_year: null,
  alumni_ielts_score: null,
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
        className="rounded-badge border border-status-amber-line bg-status-amber-bg px-1.5 py-0.5 text-[10px] font-normal text-status-amber"
      >
        ⚠ {filenames}
      </span>
    );
  }
  return (
    <span
      title={filenames}
      className="rounded-badge border border-status-green-line bg-status-green-bg px-1.5 py-0.5 text-[10px] font-normal text-status-green"
    >
      {filenames}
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
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4">
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-card border border-line bg-surface p-5 shadow-xl">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-display text-lg font-semibold text-primary">
            {step === "review" ? "Review merged profile" : "Map accepted outcome"}
          </h2>
          <button type="button" onClick={onClose} className="text-sm text-ink-muted hover:text-ink">
            ✕ close
          </button>
        </div>
        <p className="mb-3 text-sm text-ink-muted">
          {batch.documents.length} document(s), {totalPii} PII spans stripped before extraction.
          {failedDocs.length > 0 && (
            <span className="text-status-red">
              {" "}
              {failedDocs.length} document(s) failed extraction (
              {failedDocs.map((d) => d.original_filename).join(", ")}) — fill those fields
              manually.
            </span>
          )}
        </p>
        {batch.has_late_append && (
          <div className="mb-3 rounded-card border border-status-amber-line bg-status-amber-bg px-3 py-2 text-sm text-status-amber">
            These new documents could not be cross-checked against earlier documents in this
            batch for name redaction — please double-check the newly added document(s) before
            confirming.
          </div>
        )}
        {batch.merge_error && (
          <div className="mb-3 rounded-card border border-status-red-line bg-status-red-bg px-3 py-2 text-sm text-status-red">
            The AI merge failed ({batch.merge_error}) — the fields below reflect the last
            successful merge, or are empty if it has never succeeded. Close this and use "Retry
            merge" on the batch list, or correct the fields manually below.
          </div>
        )}
        {error && (
          <div className="mb-3 rounded-card border border-status-red-line bg-status-red-bg px-3 py-2 text-sm text-status-red">
            {error}
          </div>
        )}

        {step === "review" ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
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
              <LabeledNumber
                label="IELTS overall"
                value={profile.alumni_ielts_score}
                step="0.5"
                onChange={(v) => set("alumni_ielts_score", v)}
                source={batch.field_sources.alumni_ielts_score}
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
            <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={profile.alumni_moi_accepted ?? false}
                  onChange={(e) => set("alumni_moi_accepted", e.target.checked)}
                />
                MOI accepted
                <FieldSourceTag source={batch.field_sources.alumni_moi_accepted} />
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={profile.alumni_english_requirement_waived ?? false}
                  onChange={(e) => set("alumni_english_requirement_waived", e.target.checked)}
                />
                Waived — prior English-medium education
                <FieldSourceTag source={batch.field_sources.alumni_english_requirement_waived} />
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={profile.alumni_got_scholarship ?? false}
                  onChange={(e) => set("alumni_got_scholarship", e.target.checked)}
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
            {missingReasons.length > 0 && (
              <p className="text-xs text-status-amber">
                Missing: {missingReasons.map((r) => REQUIRED_FIELD_LABELS[r] ?? r).join(", ")}
              </p>
            )}
            <button
              type="button"
              disabled={busy || missingReasons.length > 0}
              onClick={() => void confirmReview()}
              className="rounded-badge bg-primary px-4 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
            >
              {busy ? "Saving…" : "Confirm profile → outcome"}
            </button>
          </div>
        ) : (
          <div className="space-y-3">
            <label className="block text-sm">
              <span className="mb-1 block text-ink-muted">Accepted university *</span>
              <select
                value={outcome.master_university_id}
                onChange={(e) =>
                  setOutcome((prev) => ({ ...prev, master_university_id: e.target.value }))
                }
                className="w-full rounded-badge border border-line bg-surface px-2 py-1.5"
              >
                <option value="">— select —</option>
                {universities.map((u) => (
                  <option key={u.master_university_id} value={u.master_university_id}>
                    {u.university_name}
                  </option>
                ))}
              </select>
            </label>
            <div className="text-sm">
              <span className="mb-1 block text-ink-muted">Country</span>
              <div className="rounded-badge border border-line bg-surface px-2 py-1.5 text-ink-muted">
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
            <div className="grid grid-cols-2 gap-3">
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
            <p className="text-xs text-ink-muted">
              Confirming writes the full profile to Postgres, generates the anonymized success
              story from the confirmed profile (never from the documents), and sends only the
              id + story embedding to Pinecone.
              {batch.alumni_id && " This amends the existing record rather than creating a new one."}
            </p>
            <button
              type="button"
              disabled={
                busy ||
                !outcome.master_university_id ||
                !outcome.enrolled_course ||
                !outcome.intake
              }
              onClick={() => void confirmOutcome()}
              className="rounded-badge bg-primary px-4 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
            >
              {busy ? "Storing…" : batch.alumni_id ? "Confirm outcome & amend" : "Confirm outcome & store"}
            </button>
          </div>
        )}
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
    <label className="block text-sm">
      <span className="mb-1 flex items-center gap-1.5 text-ink-muted">
        {label}
        <FieldSourceTag source={source} />
      </span>
      <input
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-badge border border-line bg-surface px-2 py-1.5"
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
    <label className="block text-sm">
      <span className="mb-1 flex items-center gap-1.5 text-ink-muted">
        {label}
        <FieldSourceTag source={source} />
      </span>
      <input
        type="number"
        step={step}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="w-full rounded-badge border border-line bg-surface px-2 py-1.5"
      />
    </label>
  );
}
