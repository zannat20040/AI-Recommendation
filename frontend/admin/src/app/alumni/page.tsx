"use client";

import { useCallback, useEffect, useState } from "react";
import {
  api,
  type AlumniProfile,
  type StagedBatch,
  type StoredAlumni,
  type UniversitySummary,
} from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

const FIELD_LABELS: Record<string, string> = {
  alumni_ielts_score: "IELTS overall",
  alumni_moi_accepted: "MOI accepted",
  alumni_work_experience_years: "Work experience",
  alumni_publications_count: "Publications",
  alumni_study_gap_years: "Study gap",
  alumni_got_scholarship: "Got scholarship",
  alumni_scholarship_amount: "Scholarship amount",
  alumni_tuition_budget_paid: "Tuition budget paid",
};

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
            showActionButton
          />
        )}
      </section>

      <section className="rounded-card border border-line bg-surface p-4">
        <h2 className="mb-3 text-base font-semibold">Recently stored</h2>
        <p className="mb-2 text-xs text-ink-muted">
          A document discovered after storage can be added here — it reopens the batch for
          review (see it above once added) and amends the existing record instead of creating
          a duplicate.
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
  showActionButton,
}: {
  batches: StagedBatch[];
  onReview: (batch: StagedBatch) => void;
  onAddDocuments: (batch: StagedBatch, fileList: FileList | null) => void;
  onDiscard: (batch: StagedBatch) => void;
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
                <StatusBadge status={batch.review_status} />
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
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.txt,.docx"
                    className="w-28 text-xs"
                    title="Add documents to this batch"
                    onClick={(event) => {
                      if (
                        batch.review_status === "stored" &&
                        !window.confirm(
                          `This record is already stored as ${batch.alumni_id} — adding a ` +
                            "document reopens it for correction, not a new record. Continue?",
                        )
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
  alumni_ielts_score: null,
  alumni_moi_accepted: false,
  alumni_work_experience_years: 0,
  alumni_publications_count: 0,
  alumni_study_gap_years: 0,
  alumni_tuition_budget_paid: null,
  alumni_got_scholarship: false,
  alumni_scholarship_amount: 0,
  alumni_original_pref_countries: [],
  alumni_visa_rejection_history: [],
};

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

  async function confirmReview() {
    setBusy(true);
    setError(null);
    try {
      await api.alumniReview(batch.batch_id, profile);
      onReviewed();
      setStep("outcome");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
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
        {error && (
          <div className="mb-3 rounded-card border border-status-red-line bg-status-red-bg px-3 py-2 text-sm text-status-red">
            {error}
          </div>
        )}

        {step === "review" ? (
          <div className="space-y-3">
            {(batch.field_conflicts.length > 0 ||
              (batch.bundle_conflict && batch.bundle_conflict.candidates.length > 1)) && (
              <div className="space-y-2 rounded-card border border-line bg-surface-subtle p-3 text-xs">
                {batch.bundle_conflict && batch.bundle_conflict.candidates.length > 1 && (
                  <div>
                    <p className={batch.bundle_conflict.blocking ? "text-status-red" : "text-status-amber"}>
                      Previous degree —{" "}
                      {batch.bundle_conflict.blocking
                        ? "documents disagree at the same rank; choose manually below:"
                        : `using ${batch.bundle_conflict.chosen.original_filename}. Check whether the ` +
                          "other document(s) below are a genuinely different degree or just an " +
                          "extraction inconsistency (same degree, worded differently):"}
                    </p>
                    <ul className="ml-4 list-disc">
                      {batch.bundle_conflict.candidates.map((c) => (
                        <li key={c.upload_id}>
                          <span className="font-mono">{c.original_filename}</span>: major=
                          {c.alumni_previous_major ?? "not stated"}, level=
                          {c.alumni_previous_degree_level ?? "not stated"}, CGPA=
                          {c.alumni_cgpa !== null ? c.alumni_cgpa : "not stated"}
                          {!batch.bundle_conflict!.blocking &&
                            c.upload_id === batch.bundle_conflict!.chosen.upload_id && (
                              <strong> — used</strong>
                            )}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {batch.field_conflicts.map((conflict) => (
                  <div key={conflict.field}>
                    <p className={conflict.blocking ? "text-status-red" : "text-status-amber"}>
                      {FIELD_LABELS[conflict.field] ?? conflict.field} —{" "}
                      {conflict.blocking
                        ? "required, documents disagree; choose one below:"
                        : `using ${String(conflict.chosen_value)}. Values found:`}
                    </p>
                    <ul className="ml-4 list-disc">
                      {conflict.options.map((opt, i) => (
                        <li key={i}>
                          {String(opt.value)} —{" "}
                          <span className="font-mono">
                            {opt.sources.map((s) => s.original_filename).join(", ")}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <LabeledInput
                label="Previous major *"
                value={profile.alumni_previous_major ?? ""}
                onChange={(v) => set("alumni_previous_major", v || null)}
              />
              <LabeledInput
                label="Previous degree level"
                value={profile.alumni_previous_degree_level ?? ""}
                onChange={(v) => set("alumni_previous_degree_level", v || null)}
                placeholder="e.g. Bachelors, Diploma, Postgraduate Certificate"
              />
              <LabeledNumber
                label="CGPA *"
                value={profile.alumni_cgpa}
                step="0.01"
                onChange={(v) => set("alumni_cgpa", v)}
              />
              <LabeledNumber
                label="IELTS overall"
                value={profile.alumni_ielts_score}
                step="0.5"
                onChange={(v) => set("alumni_ielts_score", v)}
              />
              <LabeledNumber
                label="Tuition budget paid (GBP/yr) *"
                value={profile.alumni_tuition_budget_paid}
                onChange={(v) => set("alumni_tuition_budget_paid", v)}
              />
              <LabeledNumber
                label="Work experience (years)"
                value={profile.alumni_work_experience_years}
                onChange={(v) => set("alumni_work_experience_years", v ?? 0)}
              />
              <LabeledNumber
                label="Publications"
                value={profile.alumni_publications_count}
                onChange={(v) => set("alumni_publications_count", v ?? 0)}
              />
              <LabeledNumber
                label="Study gap (years)"
                value={profile.alumni_study_gap_years}
                onChange={(v) => set("alumni_study_gap_years", v ?? 0)}
              />
              <LabeledNumber
                label="Scholarship amount (GBP)"
                value={profile.alumni_scholarship_amount}
                onChange={(v) => set("alumni_scholarship_amount", v ?? 0)}
              />
            </div>
            <div className="flex gap-6 text-sm">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={profile.alumni_moi_accepted ?? false}
                  onChange={(e) => set("alumni_moi_accepted", e.target.checked)}
                />
                MOI accepted
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={profile.alumni_got_scholarship ?? false}
                  onChange={(e) => set("alumni_got_scholarship", e.target.checked)}
                />
                Got scholarship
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
            />
            <button
              type="button"
              disabled={
                busy ||
                !profile.alumni_previous_major ||
                profile.alumni_cgpa === null ||
                profile.alumni_tuition_budget_paid === null
              }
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
              <label className="block text-sm">
                <span className="mb-1 block text-ink-muted">Degree level *</span>
                <select
                  value={outcome.degree_level}
                  onChange={(e) =>
                    setOutcome((prev) => ({ ...prev, degree_level: e.target.value }))
                  }
                  className="w-full rounded-badge border border-line bg-surface px-2 py-1.5"
                >
                  <option value="bachelors">bachelors</option>
                  <option value="masters">masters</option>
                  <option value="phd">phd</option>
                </select>
              </label>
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
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
}) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-ink-muted">{label}</span>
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
}: {
  label: string;
  value: number | null;
  onChange: (value: number | null) => void;
  step?: string;
}) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-ink-muted">{label}</span>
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
