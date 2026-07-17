"use client";

import { useCallback, useEffect, useState } from "react";
import {
  api,
  type AlumniProfile,
  type StagedUpload,
  type StoredAlumni,
  type UniversitySummary,
} from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

export default function AlumniPage() {
  const [pending, setPending] = useState<StagedUpload[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [reviewing, setReviewing] = useState<StagedUpload | null>(null);
  const [stored, setStored] = useState<StoredAlumni | null>(null);

  const refresh = useCallback(async () => {
    try {
      setPending(await api.alumniPending());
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
      const accepted = result.items.filter((item) => item.upload_id !== null);
      const rejected = result.items.filter((item) => item.rejected_reason !== null);
      const redactions = accepted.reduce((sum, item) => sum + item.pii_redactions, 0);
      setMessage(
        `${accepted.length} document(s) staged (${redactions} PII spans stripped before ` +
          `extraction)${rejected.length ? `; ${rejected.length} rejected` : ""}` +
          (rejected.length
            ? ` — ${rejected.map((r) => `${r.original_filename}: ${r.rejected_reason}`).join("; ")}`
            : ""),
      );
      await refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setUploading(false);
    }
  }

  return (
    <div className="space-y-4">
      <h1 className="font-display text-xl font-semibold text-primary">Alumni pipeline</h1>

      <section className="rounded-card border border-line bg-surface p-4">
        <h2 className="mb-2 text-base font-semibold">Bulk upload documents</h2>
        <p className="mb-2 text-sm text-ink-muted">
          Resume / SOP / transcript exports (.pdf, .txt, or .docx). Every file is PII-stripped
          deterministically before any AI pass; raw documents are never stored.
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
          <table className="w-full text-left text-sm">
            <thead className="text-xs uppercase text-ink-muted">
              <tr>
                <th className="py-1 pr-3">Document</th>
                <th className="py-1 pr-3">PII stripped</th>
                <th className="py-1 pr-3">Extraction</th>
                <th className="py-1 pr-3">Status</th>
                <th className="py-1">Action</th>
              </tr>
            </thead>
            <tbody>
              {pending.map((upload) => (
                <tr key={upload.upload_id} className="border-t border-line">
                  <td className="py-1.5 pr-3">
                    {upload.original_filename}
                    <div className="font-mono text-xs text-ink-muted">{upload.upload_id}</div>
                  </td>
                  <td className="py-1.5 pr-3">{upload.pii_redactions} spans</td>
                  <td className="py-1.5 pr-3">
                    {upload.extraction_error ? (
                      <StatusBadge tone="red">failed — review from blank</StatusBadge>
                    ) : (
                      <StatusBadge tone="green">extracted</StatusBadge>
                    )}
                  </td>
                  <td className="py-1.5 pr-3">
                    <StatusBadge status={upload.review_status} />
                  </td>
                  <td className="py-1.5">
                    <button
                      type="button"
                      onClick={() => setReviewing(upload)}
                      className="rounded-badge border border-line px-2 py-1 text-xs font-medium hover:bg-surface-subtle"
                    >
                      {upload.review_status === "reviewed" ? "Map outcome" : "Review"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {reviewing && (
        <ReviewModal
          upload={reviewing}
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

const EMPTY_PROFILE: AlumniProfile = {
  alumni_previous_major: null,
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

function ReviewModal({
  upload,
  onClose,
  onStored,
  onReviewed,
}: {
  upload: StagedUpload;
  onClose: () => void;
  onStored: (record: StoredAlumni) => void;
  onReviewed: () => void;
}) {
  const prefill = { ...EMPTY_PROFILE, ...upload.extracted_profile, ...upload.confirmed_profile };
  const [profile, setProfile] = useState<AlumniProfile>(prefill);
  const [step, setStep] = useState<"review" | "outcome">(
    upload.review_status === "reviewed" ? "outcome" : "review",
  );
  const [universities, setUniversities] = useState<UniversitySummary[]>([]);
  const [outcome, setOutcome] = useState({
    master_university_id: "",
    enrolled_course: "",
    intake: "",
    degree_level: "masters",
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
      await api.alumniReview(upload.upload_id, profile);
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
      onStored(await api.alumniOutcome(upload.upload_id, outcome));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  }

  return (
    // the design system's one allowed elevated moment: the modal
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4">
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-card border border-line bg-surface p-5 shadow-xl">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-display text-lg font-semibold text-primary">
            {step === "review" ? "Review extracted profile" : "Map accepted outcome"}
          </h2>
          <button type="button" onClick={onClose} className="text-sm text-ink-muted hover:text-ink">
            ✕ close
          </button>
        </div>
        <p className="mb-3 text-sm text-ink-muted">
          {upload.original_filename} — {upload.pii_redactions} PII spans stripped before
          extraction.
          {upload.extraction_error && (
            <span className="text-status-red"> Extraction failed; fill the form manually.</span>
          )}
        </p>
        {error && (
          <div className="mb-3 rounded-card border border-status-red-line bg-status-red-bg px-3 py-2 text-sm text-status-red">
            {error}
          </div>
        )}

        {step === "review" ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <LabeledInput
                label="Previous major *"
                value={profile.alumni_previous_major ?? ""}
                onChange={(v) => set("alumni_previous_major", v || null)}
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
              {busy ? "Storing…" : "Confirm outcome & store"}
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
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-ink-muted">{label}</span>
      <input
        value={value}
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
