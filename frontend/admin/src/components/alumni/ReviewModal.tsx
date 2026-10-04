import { useCallback, useEffect, useState } from "react";
import {
  api,
  ApiError,
  type AlumniProfile,
  type StagedBatch,
  type StoredAlumni,
  type UniversitySummary,
} from "@/lib/api";
import { IconAlert, IconX } from "@/components/icons";
import { BundleGroup, Checkbox, LabeledInput, LabeledNumber, LabeledSelect } from "./ReviewFormFields";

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

// Field-by-field merge: EARLIER sources win. A later source only fills a
// field the earlier one(s) left at its default (null/false/0/[]) --
// opposite of the usual "last one wins" object-merge convention, so this
// is called as coalesceProfile(merged, confirmed): the fresh AI merge wins
// per-field, the previously-confirmed profile only backfills fields the
// new merge doesn't have (e.g. after a late-append remerge).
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

export function ReviewModal({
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
  // Real fix (loading/error UI pass): a failed fetch used to just leave
  // `universities` empty with zero explanation -- the outcome step's
  // University <select> would silently show no options and a reviewer had
  // no way to tell "there are genuinely no universities" apart from "this
  // request failed." Now surfaces a real, visible message + a real retry.
  const [universitiesError, setUniversitiesError] = useState(false);
  const [outcome, setOutcome] = useState({
    master_university_id: batch.existing_outcome?.master_university_id ?? "",
    enrolled_course: batch.existing_outcome?.enrolled_course ?? "",
    intake: batch.existing_outcome?.intake ?? "",
    degree_level: batch.existing_outcome?.degree_level ?? "masters",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
          <button type="button" onClick={onClose} aria-label="Close" className="bg-transparent border-0 cursor-pointer text-ink-muted p-1"><IconX className="h-5 w-5" /></button>
        </div>

        {failedDocs.length > 0 && (
          <div className="mb-4 flex items-start gap-2 py-3 px-3.5 rounded-badge border border-status-red/28 bg-status-red/8 text-status-red-tint">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="min-w-0 flex-1 text-[12.5px] leading-[1.5]">
              <p className="m-0 font-semibold">
                Extraction failed for {failedDocs.length} document{failedDocs.length === 1 ? "" : "s"} — enter its fields manually below, or re-upload after fixing the cause:
              </p>
              {/* Real per-file reason, not a guess -- "corrupted or
                  password-protected" used to be shown for every failure
                  regardless of cause, including an unsupported file type
                  (.jpg/.png/etc, a completely different, non-password
                  issue) -- confusing and simply wrong for that case. */}
              <ul className="m-0 mt-1 pl-4 [word-break:break-word]">
                {failedDocs.map((d) => (
                  <li key={d.upload_id}>
                    <span className="font-semibold">{d.original_filename}</span>: {d.extraction_error}
                  </li>
                ))}
              </ul>
            </div>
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
              {universitiesError && (
                <div className="flex items-center gap-2 text-[12px] font-semibold text-status-red-tint">
                  <IconAlert className="h-3.5 w-3.5 shrink-0" />
                  We couldn&apos;t load the university list.
                  <button type="button" onClick={loadUniversities} className="underline underline-offset-2 cursor-pointer">
                    Retry
                  </button>
                </div>
              )}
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
