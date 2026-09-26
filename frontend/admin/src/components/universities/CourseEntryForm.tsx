import { useEffect, useRef, useState } from "react";
import type { CourseEntry, CourseEntryFields } from "@/lib/api";
import { CourseEntryFieldsFormSchema } from "@/lib/api";
import {
  clearDraft,
  formatRelativeTime,
  readDraft,
  saveDraft,
  type CourseEntryDraftEntryId,
} from "@/lib/courseEntryDraft";

type ScholarshipForm = { name: string; eligibility: string; amount: string; deadline: string };

type FormState = {
  course_name: string;
  degree_level: string;
  duration: string;
  intakes: string; // comma-separated
  study_mode: string;
  campus: string;
  programme_period: string;
  academic: string;
  english_test_type: string;
  english_min_score: string;
  english_notes: string;
  country_specific_requirements: string;
  required_documents: string; // comma-separated
  additional_requirements: string;
  tuition_annual_gbp: string;
  deposit_amount_gbp: string;
  deposit_notes: string;
  scholarships: ScholarshipForm[];
  no_scholarship: boolean;
  university_accommodation: string;
  private_accommodation: string;
  application_deadline: string;
  scholarship_deadline: string;
  deposit_deadline: string;
  cas_deadline: string;
  induction_date: string;
  course_start_date: string;
  latest_arrival_date: string;
};

function emptyForm(): FormState {
  return {
    course_name: "",
    degree_level: "",
    duration: "",
    intakes: "",
    study_mode: "",
    campus: "",
    programme_period: "",
    academic: "",
    english_test_type: "",
    english_min_score: "",
    english_notes: "",
    country_specific_requirements: "",
    required_documents: "",
    additional_requirements: "",
    tuition_annual_gbp: "",
    deposit_amount_gbp: "",
    deposit_notes: "",
    scholarships: [],
    no_scholarship: false,
    university_accommodation: "",
    private_accommodation: "",
    application_deadline: "",
    scholarship_deadline: "",
    deposit_deadline: "",
    cas_deadline: "",
    induction_date: "",
    course_start_date: "",
    latest_arrival_date: "",
  };
}

function formFromEntry(entry: CourseEntry): FormState {
  const f = entry.fields;
  return {
    course_name: f.course_details.course_name,
    degree_level: f.course_details.degree_level,
    duration: f.course_details.duration,
    intakes: f.course_details.intakes.join(", "),
    study_mode: f.course_details.study_mode,
    campus: f.course_details.campus,
    programme_period: f.course_details.programme_period,
    academic: f.entry_requirements.academic,
    english_test_type: f.entry_requirements.english_test_type ?? "",
    english_min_score: f.entry_requirements.english_min_score?.toString() ?? "",
    english_notes: f.entry_requirements.english_notes ?? "",
    country_specific_requirements: f.entry_requirements.country_specific_requirements ?? "",
    required_documents: f.entry_requirements.required_documents.join(", "),
    additional_requirements: f.entry_requirements.additional_requirements ?? "",
    tuition_annual_gbp: f.fees.tuition_annual_gbp.toString(),
    deposit_amount_gbp: f.fees.deposit_amount_gbp?.toString() ?? "",
    deposit_notes: f.fees.deposit_notes ?? "",
    scholarships: f.scholarships.map((s) => ({
      name: s.name,
      eligibility: s.eligibility,
      amount: s.amount,
      deadline: s.deadline ?? "",
    })),
    no_scholarship: f.no_scholarship,
    university_accommodation: f.accommodation.university_accommodation ?? "",
    private_accommodation: f.accommodation.private_accommodation ?? "",
    application_deadline: f.important_dates.application_deadline ?? "",
    scholarship_deadline: f.important_dates.scholarship_deadline ?? "",
    deposit_deadline: f.important_dates.deposit_deadline ?? "",
    cas_deadline: f.important_dates.cas_deadline ?? "",
    induction_date: f.enrolment.induction_date ?? "",
    course_start_date: f.enrolment.course_start_date ?? "",
    latest_arrival_date: f.enrolment.latest_arrival_date ?? "",
  };
}

function splitList(value: string): string[] {
  return value
    .split(",")
    .map((v) => v.trim())
    .filter(Boolean);
}

function orNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function buildFields(
  form: FormState,
): { fields: CourseEntryFields } | { errors: Record<string, string> } {
  const errors: Record<string, string> = {};

  // Keyed as "fees.xxx" (matching Zod's own issue.path.join(".") format for
  // these same two fields) so the manual pre-check here and the .min(0)
  // check in CourseEntryFieldsFormSchema.safeParse below both ever write to
  // the SAME error key -- a real bug (2026-08-20) had the manual check use
  // a bare, unprefixed key while a negative value (which passes this
  // check, since it's a valid finite number) fell through to Zod's own
  // prefixed key instead, rendering nowhere and silently blocking submit.
  const tuition = Number(form.tuition_annual_gbp);
  if (form.tuition_annual_gbp.trim() === "" || !Number.isFinite(tuition)) {
    errors["fees.tuition_annual_gbp"] = "Annual tuition fee is required (a number)";
  }
  let deposit: number | null = null;
  if (form.deposit_amount_gbp.trim() !== "") {
    deposit = Number(form.deposit_amount_gbp);
    if (!Number.isFinite(deposit)) errors["fees.deposit_amount_gbp"] = "Must be a number";
  }
  let englishScore: number | null = null;
  if (form.english_test_type.trim() !== "") {
    if (form.english_min_score.trim() === "") {
      errors.english_min_score = "Required when an English test type is set";
    } else {
      englishScore = Number(form.english_min_score);
      if (!Number.isFinite(englishScore)) errors.english_min_score = "Must be a number";
    }
  }
  const scholarshipErrors: string[] = [];
  if (!form.no_scholarship) {
    form.scholarships.forEach((s, i) => {
      if (!s.name.trim() || !s.eligibility.trim() || !s.amount.trim()) {
        scholarshipErrors.push(`Scholarship ${i + 1}: name, eligibility, and amount are required`);
      }
    });
  }
  if (scholarshipErrors.length > 0) errors.scholarships = scholarshipErrors.join("; ");

  const fieldsCandidate: CourseEntryFields = {
    course_details: {
      course_name: form.course_name.trim(),
      degree_level: form.degree_level.trim(),
      duration: form.duration.trim(),
      intakes: splitList(form.intakes),
      study_mode: form.study_mode.trim(),
      campus: form.campus.trim(),
      programme_period: form.programme_period.trim(),
    },
    entry_requirements: {
      academic: form.academic.trim(),
      english_test_type: orNull(form.english_test_type),
      english_min_score: englishScore,
      english_notes: orNull(form.english_notes),
      country_specific_requirements: orNull(form.country_specific_requirements),
      required_documents: splitList(form.required_documents),
      additional_requirements: orNull(form.additional_requirements),
    },
    fees: {
      tuition_annual_gbp: Number.isFinite(tuition) ? Math.trunc(tuition) : 0,
      deposit_amount_gbp: deposit !== null ? Math.trunc(deposit) : null,
      deposit_notes: orNull(form.deposit_notes),
    },
    // Mutually exclusive with a real scholarships list -- checking "no
    // scholarship" clears any entered rows (see the checkbox's own
    // onChange) so the two can never both claim to be the real state.
    scholarships: form.no_scholarship
      ? []
      : form.scholarships.map((s) => ({
          name: s.name.trim(),
          eligibility: s.eligibility.trim(),
          amount: s.amount.trim(),
          deadline: orNull(s.deadline),
        })),
    no_scholarship: form.no_scholarship,
    accommodation: {
      university_accommodation: orNull(form.university_accommodation),
      private_accommodation: orNull(form.private_accommodation),
    },
    important_dates: {
      application_deadline: orNull(form.application_deadline),
      scholarship_deadline: orNull(form.scholarship_deadline),
      deposit_deadline: orNull(form.deposit_deadline),
      cas_deadline: orNull(form.cas_deadline),
    },
    enrolment: {
      induction_date: orNull(form.induction_date),
      course_start_date: orNull(form.course_start_date),
      latest_arrival_date: orNull(form.latest_arrival_date),
    },
  };

  if (Object.keys(errors).length > 0) return { errors };

  const parsed = CourseEntryFieldsFormSchema.safeParse(fieldsCandidate);
  if (!parsed.success) {
    for (const issue of parsed.error.issues) {
      errors[issue.path.join(".")] = issue.message;
    }
    return { errors };
  }
  return { fields: parsed.data };
}

const inputClass =
  "h-9.5 w-full rounded-md border border-line bg-surface px-3 text-[13px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)";
const textareaClass = `${inputClass} h-auto py-2 resize-y`;
const labelClass = "flex flex-col gap-1.25";
const labelTextClass = "text-[12px] font-medium text-ink-black";
const errorClass = "text-[11.5px] text-status-red";
const sectionTitleClass =
  "text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-subtle mt-1 first:mt-0";
const gridClass = "grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-3";

const AUTOSAVE_DEBOUNCE_MS = 600;

export function CourseEntryForm({
  universityId,
  editingEntry,
  onSubmit,
  onCancel,
}: {
  universityId: string;
  editingEntry: CourseEntry | null;
  onSubmit: (fields: CourseEntryFields) => Promise<void>;
  onCancel: () => void;
}) {
  const draftEntryId: CourseEntryDraftEntryId = editingEntry ? editingEntry.id : "new";
  const initialDraft = readDraft<FormState>(universityId, draftEntryId);

  const [form, setForm] = useState<FormState>(() =>
    // Merged over emptyForm() (not used bare) -- a draft saved to
    // localStorage before a new FormState field existed (real bug found
    // 2026-09-27: no_scholarship) would otherwise leave that key
    // `undefined`, and a checkbox/input starting undefined then becoming
    // a real boolean/string mid-render is exactly React's "uncontrolled
    // to controlled" warning. readDraft does no schema validation at all
    // (plain JSON.parse), so this is the one place that can backfill
    // missing keys for an old draft.
    initialDraft
      ? { ...emptyForm(), ...initialDraft.form }
      : editingEntry
        ? formFromEntry(editingEntry)
        : emptyForm(),
  );
  const [restoredDraftSavedAt, setRestoredDraftSavedAt] = useState<number | null>(
    initialDraft?.savedAt ?? null,
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  // Skip the very first autosave effect run -- otherwise a freshly-opened
  // edit form (no real change yet) would immediately write an identical
  // "draft" of the pristine server state, and the NEXT mount would show a
  // misleading "restored an unsaved draft" banner for a draft that was
  // never actually edited.
  const isFirstRender = useRef(true);

  useEffect(() => {
    if (isFirstRender.current) {
      isFirstRender.current = false;
      return;
    }
    const timeout = setTimeout(() => {
      saveDraft(universityId, draftEntryId, form);
    }, AUTOSAVE_DEBOUNCE_MS);
    return () => clearTimeout(timeout);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- universityId/draftEntryId are stable for this form instance's lifetime (a new entry/university means a new CourseEntryForm mount, via React's own key)
  }, [form]);

  const isStaleDraft =
    restoredDraftSavedAt !== null &&
    editingEntry !== null &&
    new Date(editingEntry.updated_at).getTime() > restoredDraftSavedAt;

  function handleDiscardDraft() {
    clearDraft(universityId, draftEntryId);
    setRestoredDraftSavedAt(null);
    setForm(editingEntry ? formFromEntry(editingEntry) : emptyForm());
  }

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  function setScholarship(index: number, patch: Partial<ScholarshipForm>) {
    setForm((prev) => ({
      ...prev,
      scholarships: prev.scholarships.map((s, i) => (i === index ? { ...s, ...patch } : s)),
    }));
  }

  function addScholarship() {
    setForm((prev) => ({
      ...prev,
      scholarships: [...prev.scholarships, { name: "", eligibility: "", amount: "", deadline: "" }],
    }));
  }

  function removeScholarship(index: number) {
    setForm((prev) => ({ ...prev, scholarships: prev.scholarships.filter((_, i) => i !== index) }));
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const result = buildFields(form);
    if ("errors" in result) {
      setErrors(result.errors);
      return;
    }
    setErrors({});
    setSaving(true);
    try {
      await onSubmit(result.fields);
      clearDraft(universityId, draftEntryId);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      noValidate
      className="bg-surface rounded-[14px] border border-line flex flex-col overflow-hidden"
    >
      <div className="pt-5 px-5.5 pb-3.5 border-b border-[#EEF0F5]">
        <div className="font-display text-[17px] font-bold tracking-[-0.025em] text-ink-strong text-pretty">
          {editingEntry ? "Edit course" : "Add course"}
        </div>
        <div className="mt-1 text-[12px] text-[#8A93A3]">
          A PDF is generated fresh from this data every time it's downloaded.
        </div>
      </div>

      {restoredDraftSavedAt !== null && (
        <div className="mx-5.5 mt-4 flex items-start justify-between gap-3 rounded-lg border border-status-amber/30 bg-health-amber/10 px-3.5 py-2.5">
          <div className="text-[12.5px] text-status-amber">
            <p className="font-semibold">
              Restored an unsaved draft from {formatRelativeTime(restoredDraftSavedAt, Date.now())}.
            </p>
            {isStaleDraft && (
              <p className="mt-1">
                This course may have been edited by someone else since this draft was saved — review
                carefully before saving.
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={handleDiscardDraft}
            className="shrink-0 cursor-pointer bg-transparent border-0 text-[11.5px] font-semibold text-status-amber underline"
          >
            Discard draft
          </button>
        </div>
      )}

      <div className="px-5.5 py-4.5 flex flex-col gap-4">
        <div className={sectionTitleClass}>Course Details</div>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>Course name</span>
            <input
              value={form.course_name}
              onChange={(e) => set("course_name", e.target.value)}
              placeholder="MBA"
              className={inputClass}
            />
            {errors["course_details.course_name"] && (
              <span className={errorClass}>{errors["course_details.course_name"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Degree level</span>
            <input
              value={form.degree_level}
              onChange={(e) => set("degree_level", e.target.value)}
              placeholder="MBA"
              className={inputClass}
            />
            {errors["course_details.degree_level"] && (
              <span className={errorClass}>{errors["course_details.degree_level"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Duration</span>
            <input
              value={form.duration}
              onChange={(e) => set("duration", e.target.value)}
              placeholder="1 year full-time"
              className={inputClass}
            />
            {errors["course_details.duration"] && (
              <span className={errorClass}>{errors["course_details.duration"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Study mode</span>
            <input
              value={form.study_mode}
              onChange={(e) => set("study_mode", e.target.value)}
              placeholder="Full-time"
              className={inputClass}
            />
            {errors["course_details.study_mode"] && (
              <span className={errorClass}>{errors["course_details.study_mode"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Campus</span>
            <input
              value={form.campus}
              onChange={(e) => set("campus", e.target.value)}
              placeholder="Uxbridge Campus, London"
              className={inputClass}
            />
            {errors["course_details.campus"] && (
              <span className={errorClass}>{errors["course_details.campus"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Programme period</span>
            <input
              value={form.programme_period}
              onChange={(e) => set("programme_period", e.target.value)}
              placeholder="Undergraduate Programmes 2026-27"
              className={inputClass}
            />
            {errors["course_details.programme_period"] && (
              <span className={errorClass}>{errors["course_details.programme_period"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Intakes (comma-separated)</span>
            <input
              value={form.intakes}
              onChange={(e) => set("intakes", e.target.value)}
              placeholder="September 2026, January 2027"
              className={inputClass}
            />
            {errors["course_details.intakes"] && (
              <span className={errorClass}>{errors["course_details.intakes"]}</span>
            )}
          </label>
        </div>

        <div className={sectionTitleClass}>Entry Requirements</div>
        <label className={labelClass}>
          <span className={labelTextClass}>Academic requirement</span>
          <textarea
            value={form.academic}
            onChange={(e) => set("academic", e.target.value)}
            placeholder="Enter as percentage or UK classification, e.g. '60%' or '2:1' — not a raw GPA number."
            rows={2}
            className={textareaClass}
          />
          {errors["entry_requirements.academic"] && (
            <span className={errorClass}>{errors["entry_requirements.academic"]}</span>
          )}
        </label>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>English test type</span>
            <input
              value={form.english_test_type}
              onChange={(e) => set("english_test_type", e.target.value)}
              placeholder="IELTS"
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>English minimum score</span>
            <input
              value={form.english_min_score}
              onChange={(e) => set("english_min_score", e.target.value)}
              placeholder="6.5"
              className={inputClass}
            />
            {errors.english_min_score && (
              <span className={errorClass}>{errors.english_min_score}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>English notes</span>
            <input
              value={form.english_notes}
              onChange={(e) => set("english_notes", e.target.value)}
              placeholder="no component below 5.5"
              className={inputClass}
            />
          </label>
        </div>
        <label className={labelClass}>
          <span className={labelTextClass}>Country-specific requirement</span>
          <textarea
            value={form.country_specific_requirements}
            onChange={(e) => set("country_specific_requirements", e.target.value)}
            rows={2}
            className={textareaClass}
          />
        </label>
        <label className={labelClass}>
          <span className={labelTextClass}>Required documents (comma-separated)</span>
          <input
            value={form.required_documents}
            onChange={(e) => set("required_documents", e.target.value)}
            placeholder="Degree certificate, Transcript, Passport"
            className={inputClass}
          />
        </label>
        <label className={labelClass}>
          <span className={labelTextClass}>Additional requirement</span>
          <textarea
            value={form.additional_requirements}
            onChange={(e) => set("additional_requirements", e.target.value)}
            rows={2}
            className={textareaClass}
          />
        </label>

        <div className={sectionTitleClass}>Fees</div>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>Annual tuition fee (GBP)</span>
            <input
              value={form.tuition_annual_gbp}
              onChange={(e) => set("tuition_annual_gbp", e.target.value)}
              placeholder="24500"
              className={inputClass}
            />
            {errors["fees.tuition_annual_gbp"] && (
              <span className={errorClass}>{errors["fees.tuition_annual_gbp"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Deposit amount (GBP)</span>
            <input
              value={form.deposit_amount_gbp}
              onChange={(e) => set("deposit_amount_gbp", e.target.value)}
              placeholder="4000"
              className={inputClass}
            />
            {errors["fees.deposit_amount_gbp"] && (
              <span className={errorClass}>{errors["fees.deposit_amount_gbp"]}</span>
            )}
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Deposit notes</span>
            <input
              value={form.deposit_notes}
              onChange={(e) => set("deposit_notes", e.target.value)}
              placeholder="non-refundable"
              className={inputClass}
            />
          </label>
        </div>

        <div className={sectionTitleClass}>Scholarships</div>
        <label className="flex items-center gap-2 text-[12.5px] font-medium text-ink-muted cursor-pointer">
          <input
            type="checkbox"
            checked={form.no_scholarship}
            onChange={(e) => {
              const checked = e.target.checked;
              setForm((prev) => ({
                ...prev,
                no_scholarship: checked,
                // Checking this and having entered rows can't both be
                // real -- clear the rows so there's nothing stale left
                // to re-check the box and accidentally resubmit.
                scholarships: checked ? [] : prev.scholarships,
              }));
            }}
            className="h-3.5 w-3.5 accent-primary cursor-pointer"
          />
          No scholarship available for this course
        </label>
        {errors.scholarships && <span className={errorClass}>{errors.scholarships}</span>}
        {!form.no_scholarship && (
        <div className="flex flex-col gap-3">
          {form.scholarships.map((s, i) => (
            <div key={i} className="rounded-md border border-line p-3 flex flex-col gap-2.5">
              <div className="flex items-center justify-between">
                <span className="text-[11.5px] font-semibold text-ink-muted">
                  Scholarship {i + 1}
                </span>
                <button
                  type="button"
                  onClick={() => removeScholarship(i)}
                  className="text-[11.5px] font-semibold text-status-red cursor-pointer bg-transparent border-0"
                >
                  Remove
                </button>
              </div>
              <div className={gridClass}>
                <label className={labelClass}>
                  <span className={labelTextClass}>Name</span>
                  <input
                    value={s.name}
                    onChange={(e) => setScholarship(i, { name: e.target.value })}
                    className={inputClass}
                  />
                </label>
                <label className={labelClass}>
                  <span className={labelTextClass}>Amount</span>
                  <input
                    value={s.amount}
                    onChange={(e) => setScholarship(i, { amount: e.target.value })}
                    placeholder="Up to 50% tuition fee waiver"
                    className={inputClass}
                  />
                </label>
                <label className={labelClass}>
                  <span className={labelTextClass}>Deadline</span>
                  <input
                    type="date"
                    value={s.deadline}
                    onChange={(e) => setScholarship(i, { deadline: e.target.value })}
                    className={inputClass}
                  />
                </label>
              </div>
              <label className={labelClass}>
                <span className={labelTextClass}>Eligibility</span>
                <textarea
                  value={s.eligibility}
                  onChange={(e) => setScholarship(i, { eligibility: e.target.value })}
                  rows={2}
                  className={textareaClass}
                />
              </label>
            </div>
          ))}
          <button
            type="button"
            onClick={addScholarship}
            className="self-start text-[12px] font-semibold text-primary cursor-pointer bg-transparent border-0"
          >
            + Add scholarship
          </button>
        </div>
        )}

        <div className={sectionTitleClass}>Accommodation</div>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>University accommodation</span>
            <textarea
              value={form.university_accommodation}
              onChange={(e) => set("university_accommodation", e.target.value)}
              rows={2}
              className={textareaClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Private accommodation</span>
            <textarea
              value={form.private_accommodation}
              onChange={(e) => set("private_accommodation", e.target.value)}
              rows={2}
              className={textareaClass}
            />
          </label>
        </div>

        <div className={sectionTitleClass}>Important Dates</div>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>Application deadline</span>
            <input
              type="date"
              value={form.application_deadline}
              onChange={(e) => set("application_deadline", e.target.value)}
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Scholarship deadline</span>
            <input
              type="date"
              value={form.scholarship_deadline}
              onChange={(e) => set("scholarship_deadline", e.target.value)}
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Deposit deadline</span>
            <input
              type="date"
              value={form.deposit_deadline}
              onChange={(e) => set("deposit_deadline", e.target.value)}
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>CAS deadline</span>
            <input
              type="date"
              value={form.cas_deadline}
              onChange={(e) => set("cas_deadline", e.target.value)}
              className={inputClass}
            />
          </label>
        </div>

        <div className={sectionTitleClass}>Enrolment</div>
        <div className={gridClass}>
          <label className={labelClass}>
            <span className={labelTextClass}>Induction date</span>
            <input
              type="date"
              value={form.induction_date}
              onChange={(e) => set("induction_date", e.target.value)}
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Course start date</span>
            <input
              type="date"
              value={form.course_start_date}
              onChange={(e) => set("course_start_date", e.target.value)}
              className={inputClass}
            />
          </label>
          <label className={labelClass}>
            <span className={labelTextClass}>Latest arrival date</span>
            <input
              type="date"
              value={form.latest_arrival_date}
              onChange={(e) => set("latest_arrival_date", e.target.value)}
              className={inputClass}
            />
          </label>
        </div>
      </div>

      <div className="flex justify-end gap-2 px-5.5 py-4 border-t border-[#EEF0F5]">
        <button
          type="button"
          onClick={onCancel}
          className="h-9 px-3.5 rounded-[7px] border border-line bg-surface font-sans text-[13px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={saving}
          className={`h-9 px-4 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[13px] font-semibold cursor-pointer hover:bg-primary ${saving ? "opacity-50" : "opacity-100"}`}
        >
          {saving ? "Saving…" : editingEntry ? "Save changes" : "Add course"}
        </button>
      </div>
    </form>
  );
}
