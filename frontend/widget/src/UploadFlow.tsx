import type { ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";
import {
  CGPA_SCALES,
  reviewSubmission,
  searchMatchesWithRetry,
  submitDocuments,
  type CgpaScale,
  type ExtractedFieldsResponse,
  type FieldSourceInfo,
  type MatchResult,
  type ReviewSubmissionRequest,
  type StudentProfilePayload,
  type WidgetSubmissionResponse,
} from "./api";
import { ClassificationResult } from "./ClassificationResult";
import { validateCountryList, validateSingleCountry } from "./countries";
import { MatchResults } from "./MatchResults";
import { PhoneCountrySelect } from "./PhoneCountrySelect";
import { PHONE_COUNTRIES } from "./phoneCountries";
import { CGPA_STEP, ENGLISH_TEST_SCORE_RANGES, IELTS_SCORE_STEP } from "./steps";
import { TagChipInput } from "./TagChipInput";
import { WidgetShell } from "./WidgetShell";

type Phase = "files" | "contact" | "uploading" | "review" | "submitting" | "result" | "error";

const ACCEPTED_EXTENSIONS = ".pdf,.docx,.txt";

function UploadIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-4.5 tw:w-4.5" aria-hidden="true">
      <path d="M12 15V4M8 8l4-4 4 4" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function RemoveIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-3 tw:w-3" aria-hidden="true">
      <path d="m4 4 8 8M12 4l-8 8" stroke-linecap="round" />
    </svg>
  );
}

function Spinner() {
  return (
    <span
      aria-hidden="true"
      class="tw:h-9 tw:w-9 tw:animate-[spin_0.9s_linear_infinite] tw:rounded-full tw:border-[3px] tw:border-widget-border tw:border-t-widget-primary"
    />
  );
}

// Mirrors the review-modal source-tag pattern from the admin panel
// (frontend/admin/src/app/alumni/page.tsx's FieldSourceTag) but simplified
// for a student: just the filename(s), a warning style when sources
// disagreed. No per-source upload_id, no click-through -- a student has no
// use for that level of detail. Note: the field_sources API only tells us
// WHICH documents disagreed, never each one's individual value, so (same
// as the admin panel) there's no real per-source value to offer a picker
// over -- this is a passive indicator, not an interactive control.
function SourceTag({ source }: { source?: FieldSourceInfo }) {
  if (!source || source.filenames.length === 0) return null;
  const filenames = source.filenames.join(", ");
  // Conflict = amber ("needs a look"), not red -- red stays reserved for
  // genuine errors/destructive actions (matches the admin panel's status-
  // color split and its --color-health-amber token, same #ffb43c value).
  const cls = source.conflicting
    ? "tw:border-[#EADFC4] tw:bg-[rgba(217,145,32,0.12)] tw:text-[#B4791A]"
    : "tw:border-widget-border tw:bg-[#F1F3F8] tw:text-widget-ink-faint";
  return (
    <span
      title={source.conflicting ? `Sources disagree: ${filenames}` : filenames}
      class={`tw:max-w-[220px] tw:truncate tw:rounded-full tw:border tw:px-[9px] tw:h-5 tw:text-[10px] tw:font-semibold tw:leading-5 tw:font-mono tw:inline-flex tw:items-center ${cls}`}
    >
      {filenames}
    </span>
  );
}

function FieldLabel({ children, source }: { children: ComponentChildren; source?: FieldSourceInfo }) {
  return (
    <div class="tw:mb-2 tw:flex tw:flex-wrap tw:items-center tw:gap-2">
      <span class="tw:text-[12.5px] tw:font-semibold tw:text-[#0C1730]">{children}</span>
      <SourceTag source={source} />
    </div>
  );
}

const FIELD_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:h-10 tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface";

function borderClass(hasError: boolean): string {
  return hasError ? "tw:border-widget-error/50" : "tw:border-widget-border";
}

// True on-screen (JSX) order of every error-bearing review field -- NOT the
// order handleReviewSubmit validates them in, which differs (e.g.
// desired_degree_level/desired_course are validated before cgpa/
// grade_descriptor there, but rendered after them here). Object.keys(errors)
// would follow validation order, so picking "the first error" from it can
// point at a field that isn't actually the topmost one on screen -- this
// array is what scroll-to-first-error uses instead.
const FIELD_ORDER = [
  "previous_major",
  "previous_degree_level",
  "cgpa",
  "grade_descriptor",
  "desired_degree_level",
  "desired_course",
  "english_test_score",
  "work_experience_years",
  "publications_count",
  "nationality",
  "current_residence_country",
  "visa_rejection_history",
  "budget_annual_gbp",
  "preferred_countries",
  "priority",
] as const;

// Contact phase (name/email/phone) uses a slightly larger radius/padding
// than the review screen's fields per the reference design -- its own
// constant rather than reusing FIELD_INPUT_CLASSES, since that one matches
// the review screen's inputs exactly (10px radius, 14px/12px padding) and
// isn't meant to double as the contact screen's (11px radius, 16px/13px).
const CONTACT_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:h-10 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface";

type ReviewForm = {
  previous_major: string;
  previous_degree_level: string;
  cgpa_scale: CgpaScale;
  cgpa: string;
  grade_descriptor: string;
  desired_degree_level: string;
  desired_course: string;
  has_english_test: boolean;
  english_test_type: "ielts" | "pte" | "toefl" | "other";
  english_test_score: string;
  previous_education_fully_english: boolean;
  moi_accepted: boolean;
  work_experience_years: string;
  publications_count: string;
  visa_rejection_history: string[];
  budget_annual_gbp: string;
  preferred_countries: string[];
  intake_preference: string;
  scholarship_required: boolean;
  nationality: string;
  current_residence_country: string;
  // Mandatory (unlike every other boolean field on this form): a plain
  // checkbox can't distinguish "unanswered" from "answered No", so this is
  // tri-state and starts null -- handleReviewSubmit blocks submission until
  // it's explicitly set. The ONE real "should a counsellor reach out"
  // signal for this flow (2026-08-01 consolidation) -- the contact
  // screen's old standalone opt-in checkbox asked the same real question
  // and has been removed.
  priority: "high" | "low" | null;
};

function initialReviewForm(extracted: ExtractedFieldsResponse): ReviewForm {
  return {
    previous_major: extracted.previous_major ?? "",
    previous_degree_level: extracted.previous_degree_level ?? "",
    cgpa_scale: 4,
    cgpa: extracted.cgpa != null ? String(extracted.cgpa) : "",
    grade_descriptor: extracted.grade_descriptor ?? "",
    desired_degree_level: "",
    desired_course: "",
    has_english_test: extracted.english_test != null,
    english_test_type: extracted.english_test?.test_type ?? "ielts",
    english_test_score: extracted.english_test != null ? String(extracted.english_test.score) : "",
    // extracted values default the checkbox; null (nothing stated) starts
    // unchecked, same as the chat flow's own yes/no default
    previous_education_fully_english: extracted.previous_education_fully_english ?? false,
    moi_accepted: extracted.moi_accepted ?? false,
    work_experience_years:
      extracted.work_experience_years != null ? String(extracted.work_experience_years) : "",
    publications_count:
      extracted.publications_count != null ? String(extracted.publications_count) : "",
    visa_rejection_history: extracted.visa_rejection_history,
    budget_annual_gbp: "",
    preferred_countries: [],
    intake_preference: "",
    // never document-extracted (see ExtractedFieldsResponse), so this
    // always starts unchecked, same as budget/preferred_countries/intake
    // above -- manual-only, filled in fresh at review time.
    scholarship_required: false,
    nationality: extracted.nationality ?? "",
    current_residence_country: extracted.current_residence_country ?? "",
    priority: null,
  };
}

export function UploadFlow({ onBack }: { onBack: () => void }) {
  const [phase, setPhase] = useState<Phase>("files");
  const [files, setFiles] = useState<File[]>([]);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  // Manual-only in this flow -- unlike ChatFlow, there is no residence-country
  // answer yet at this point (document extraction, which is the only source
  // of current_residence_country here, hasn't run until AFTER this contact
  // phase; see UploadFlow's own phase order). Always starts unselected.
  const [phoneCountry, setPhoneCountry] = useState<string | null>(null);
  const [contactError, setContactError] = useState<string | null>(null);

  const [submissionId, setSubmissionId] = useState<string | null>(null);
  const [fieldSources, setFieldSources] = useState<Record<string, FieldSourceInfo>>({});
  const [documentErrors, setDocumentErrors] = useState<Record<string, string>>({});
  const [form, setForm] = useState<ReviewForm | null>(null);
  const [formErrors, setFormErrors] = useState<Record<string, string>>({});

  const [result, setResult] = useState<WidgetSubmissionResponse | null>(null);
  const [matchResult, setMatchResult] = useState<MatchResult | null>(null);
  const [matchLoading, setMatchLoading] = useState(false);
  const [matchError, setMatchError] = useState<string | null>(null);
  // Kept so the "Try again" button (MatchResults.tsx) can re-run the exact
  // same search after searchMatchesWithRetry's own automatic retry also
  // fails -- never re-collected from the student, since they already
  // provided it once.
  const [matchPayload, setMatchPayload] = useState<StudentProfilePayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fieldRefs = useRef<Record<string, HTMLElement | null>>({});

  async function runMatchSearch(payload: StudentProfilePayload) {
    setMatchPayload(payload);
    setMatchLoading(true);
    setMatchError(null);
    try {
      setMatchResult(await searchMatchesWithRetry(payload));
    } catch (exc) {
      console.error("matching search failed after retry:", exc);
      setMatchError("failed");
    } finally {
      setMatchLoading(false);
    }
  }

  function set<K extends keyof ReviewForm>(key: K, value: ReviewForm[K]) {
    setForm((prev) => (prev ? { ...prev, [key]: value } : prev));
    // clear a stale error the moment this field changes -- otherwise a
    // corrected value (e.g. "uk" after "xyzzy") keeps showing the error
    // from the PRIOR value until the next Submit attempt re-validates it
    setFormErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }

  // Same chip-per-token validation as the chat flow's own country tags
  // (handleTagAdd there) -- a country is checked and added the moment it's
  // typed, instead of only being parsed once as a whole comma-joined string
  // on Submit.
  function addCountryTag(field: "visa_rejection_history" | "preferred_countries", rawToken: string) {
    const result = validateCountryList(rawToken);
    if (!result.ok) {
      const quoted = result.invalidTokens.map((t) => `"${t}"`).join(", ");
      setFormErrors((prev) => ({
        ...prev,
        [field]: `We couldn't recognize ${quoted} as a country. Try a full country name.`,
      }));
      return;
    }
    setFormErrors((prev) => {
      if (!(field in prev)) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
    setForm((prev) => (prev ? { ...prev, [field]: [...prev[field], ...result.names] } : prev));
  }

  function removeCountryTag(field: "visa_rejection_history" | "preferred_countries", index: number) {
    setForm((prev) => (prev ? { ...prev, [field]: prev[field].filter((_, i) => i !== index) } : prev));
  }

  function handleFilesChosen(event: Event) {
    const picked = Array.from((event.target as HTMLInputElement).files ?? []);
    setFiles((prev) => [...prev, ...picked]);
  }

  function removeFile(index: number) {
    setFiles((prev) => prev.filter((_, i) => i !== index));
  }

  function handleContactSubmit(event: Event) {
    event.preventDefault();
    const trimmedName = name.trim();
    const trimmedEmail = email.trim();
    const trimmedPhone = phone.trim();
    if (!trimmedName || !/\p{L}/u.test(trimmedName)) {
      setContactError("Please enter your name.");
      return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setContactError("Please enter a valid email address.");
      return;
    }
    // Always required here -- there's no auto-selection possible in this
    // flow (see phoneCountry's own comment above), so this is the one and
    // only gate; unlike ChatFlow there's no "already pre-filled" shortcut.
    const country = PHONE_COUNTRIES.find((c) => c.iso2 === phoneCountry);
    if (!country) {
      setContactError("Please select your phone's country code.");
      return;
    }
    if (/[a-zA-Z]/.test(trimmedPhone) || trimmedPhone.replace(/\D/g, "").length < 7) {
      setContactError("Please enter a valid phone number (at least 7 digits, no letters).");
      return;
    }
    setContactError(null);
    const fullPhone = `+${country.dialCode} ${trimmedPhone}`;
    setPhone(fullPhone);
    setPhase("uploading");
    void doUpload(trimmedName, trimmedEmail, fullPhone);
  }

  async function doUpload(uploadName: string, uploadEmail: string, uploadPhone: string) {
    try {
      const response = await submitDocuments(files, {
        name: uploadName,
        email: uploadEmail,
        phone: uploadPhone,
        // Consolidated (2026-08-01): the standalone opt-in checkbox that
        // used to live on this contact screen is gone -- the review
        // screen's single mandatory "Would you like a counsellor to reach
        // out to you directly?" toggle is now the ONE real signal (see
        // priority on ReviewSubmissionRequest), asked once, after the
        // student has actually seen their full profile. This field can't
        // be answered yet at this point in the flow, so it's always false
        // here.
        consent_to_contact: false,
        cgpa_scale: 4,
        desired_degree_level: "", // collected on the review screen instead --
        // it can never come from a document, same reasoning as budget/
        // countries/intake below
        desired_course: null,
        budget_annual_gbp: null,
        preferred_countries: [],
        intake_preference: null,
      });
      setSubmissionId(response.submission_id);
      setFieldSources(response.field_sources);
      setDocumentErrors(response.document_errors);
      setForm(initialReviewForm(response.extracted_fields));
      setPhase("review");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      setPhase("error");
    }
  }

  function handleReviewSubmit(event: Event) {
    event.preventDefault();
    if (!form || !submissionId) return;
    const errors: Record<string, string> = {};

    if (!form.previous_major.trim() || !/\p{L}/u.test(form.previous_major)) {
      errors.previous_major = "Required, and must include a letter.";
    }
    if (!form.previous_degree_level.trim() || !/\p{L}/u.test(form.previous_degree_level)) {
      errors.previous_degree_level = "Required, and must include a letter.";
    }
    if (!form.desired_degree_level.trim() || !/\p{L}/u.test(form.desired_degree_level)) {
      errors.desired_degree_level = "Required, and must include a letter.";
    }
    if (form.desired_course.trim() && !/\p{L}/u.test(form.desired_course)) {
      errors.desired_course = "Must include a letter, or leave it blank.";
    }
    // intake_preference is exempt from the letter rule (a bare year like
    // "2026" is legitimate) -- matching steps.ts's skipLetterCheck; no
    // check needed here at all.

    // cgpa is optional: a qualitative-only grading system (UK Honours
    // classes, Masters Distinction/Merit/Pass) has no numeric CGPA at all --
    // grade_descriptor below satisfies the requirement just as well. Both
    // can also be filled in together.
    let cgpaNum: number | null = null;
    if (form.cgpa.trim() !== "") {
      cgpaNum = Number(form.cgpa);
      if (Number.isNaN(cgpaNum)) {
        errors.cgpa = "Please enter a number.";
      } else if (cgpaNum < 0 || cgpaNum > form.cgpa_scale) {
        errors.cgpa = `Must be between 0 and ${form.cgpa_scale}.`;
      }
    }
    if (form.cgpa.trim() === "" && !form.grade_descriptor.trim()) {
      errors.cgpa = "Enter a CGPA/GPA, or a grade descriptor below, or both.";
    }
    if (form.grade_descriptor.trim() && !/\p{L}/u.test(form.grade_descriptor)) {
      errors.grade_descriptor = "Must include a letter, or leave it blank.";
    }

    // range depends on test_type -- IELTS 0-9, PTE 10-90, TOEFL 0-120,
    // "other" a generous sanity ceiling only. Mirrors the backend's
    // EnglishTestSchema validator and the chat flow's own check.
    let englishScoreNum: number | null = null;
    if (form.has_english_test) {
      englishScoreNum = Number(form.english_test_score);
      const range =
        ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ?? ENGLISH_TEST_SCORE_RANGES.ielts;
      if (form.english_test_score.trim() === "" || Number.isNaN(englishScoreNum)) {
        errors.english_test_score = "Please enter a number.";
      } else if (englishScoreNum < range.min || englishScoreNum > range.max) {
        errors.english_test_score =
          `Must be between ${range.min} and ${range.max} for ${form.english_test_type.toUpperCase()}.`;
      }
    }

    let workYearsNum = 0;
    if (form.work_experience_years.trim() !== "") {
      workYearsNum = Number(form.work_experience_years);
      if (Number.isNaN(workYearsNum) || workYearsNum < 0) {
        errors.work_experience_years = "Please enter a number.";
      }
    }
    let publicationsNum = 0;
    if (form.publications_count.trim() !== "") {
      publicationsNum = Number(form.publications_count);
      if (Number.isNaN(publicationsNum) || publicationsNum < 0) {
        errors.publications_count = "Please enter a number.";
      }
    }

    // Already validated country-by-country as each chip was added
    // (addCountryTag) -- nothing left to re-parse here.
    const visaCountries = form.visa_rejection_history;

    // Single-value counterpart of the same country check -- only run when
    // non-blank, since both are optional (matches every other optional
    // field's "only validate if provided" pattern here).
    let nationalityValue: string | null = null;
    if (form.nationality.trim()) {
      const result = validateSingleCountry(form.nationality.trim());
      if (!result.ok) {
        errors.nationality = `We couldn't recognize "${result.invalidToken}" as a country. Try a full country name.`;
      } else {
        nationalityValue = result.name;
      }
    }
    let residenceValue: string | null = null;
    if (form.current_residence_country.trim()) {
      const result = validateSingleCountry(form.current_residence_country.trim());
      if (!result.ok) {
        errors.current_residence_country = `We couldn't recognize "${result.invalidToken}" as a country. Try a full country name.`;
      } else {
        residenceValue = result.name;
      }
    }

    let budgetNum: number | null = null;
    if (form.budget_annual_gbp.trim() !== "") {
      budgetNum = Number(form.budget_annual_gbp);
      if (Number.isNaN(budgetNum) || budgetNum < 0) {
        errors.budget_annual_gbp = "Please enter a number.";
      }
    }

    const preferredCountries = form.preferred_countries;

    if (form.priority === null) {
      errors.priority = "Please select an option.";
    }

    if (Object.keys(errors).length > 0) {
      setFormErrors(errors);
      const firstErrorKey = FIELD_ORDER.find((key) => key in errors);
      if (firstErrorKey) {
        fieldRefs.current[firstErrorKey]?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      return;
    }
    setFormErrors({});
    setPhase("submitting");
    void doFinalize({
      previous_major: form.previous_major.trim(),
      previous_degree_level: form.previous_degree_level.trim(),
      cgpa: cgpaNum,
      grade_descriptor: form.grade_descriptor.trim() || null,
      cgpa_scale: form.cgpa_scale,
      desired_degree_level: form.desired_degree_level.trim(),
      desired_course: form.desired_course.trim() || null,
      english_test: form.has_english_test
        ? { test_type: form.english_test_type, score: englishScoreNum! }
        : null,
      // only meaningful (and only shown) when there's no english_test --
      // still sent as a plain false otherwise, matching the chat flow's
      // own default
      previous_education_fully_english: !form.has_english_test
        ? form.previous_education_fully_english
        : false,
      moi_accepted: !form.has_english_test ? form.moi_accepted : false,
      work_experience:
        workYearsNum > 0
          ? { years: workYearsNum, publications_count: publicationsNum }
          : null,
      visa_rejection_history: visaCountries,
      budget_annual_gbp: budgetNum,
      preferred_countries: preferredCountries,
      intake_preference: form.intake_preference.trim() || null,
      scholarship_required: form.scholarship_required,
      nationality: nationalityValue,
      current_residence_country: residenceValue,
      priority: form.priority!,
    });
  }

  async function doFinalize(payload: ReviewSubmissionRequest) {
    try {
      const response = await reviewSubmission(submissionId!, payload);
      setResult(response);
      setPhase("result");
      if (response.status === "classified") {
        await runMatchSearch({ ...payload, name, email, phone, submission_id: submissionId });
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      setPhase("error");
    }
  }

  return (
    <WidgetShell
      onBack={onBack}
      title={phase === "review" ? "Review your details" : phase === "uploading" ? "Analysing" : phase === "result" ? "All done" : phase === "files" ? "Upload documents" : "Upload documents"}
      subtitle={phase === "review" ? "Everything here is editable before you submit" : phase === "uploading" ? "This usually takes a few seconds" : phase === "result" ? "We'll be in touch shortly" : phase === "contact" ? "Last step before we analyse" : "PDF, DOCX or JPG"}
    >
      <div
        class={
          phase === "review"
            ? "tw:min-h-0 tw:flex-1 tw:overflow-y-auto tw:px-[18px] tw:py-5"
            : "tw:min-h-0 tw:flex-1 tw:overflow-y-auto tw:px-[18px] tw:py-5"
        }
      >
        {phase === "files" && (
          <div class="tw:flex tw:flex-col tw:gap-[14px]">
            <p class="tw:text-[13.5px] tw:leading-[1.6] tw:text-widget-ink-nav tw:text-pretty">
              Add your transcript, certificate, CV or IELTS score report. We'll read the details out of them so you don't have to type anything twice.
            </p>
            <label
              class="tw:flex tw:cursor-pointer tw:flex-col tw:items-center tw:gap-2 tw:text-center tw:rounded-xl tw:border-[1.5px] tw:border-dashed tw:border-[#C9D9F2] tw:bg-[#F6F9FF] tw:px-[18px] tw:py-[26px] tw:hover:bg-[#EEF3FC] tw:hover:border-[#9FBBE6]"
              onDragOver={(e) => { e.preventDefault(); }}
              onDrop={(e) => { e.preventDefault(); handleFilesChosen({ target: { files: e.dataTransfer?.files ?? null } } as unknown as Event); }}
            >
              <input type="file" multiple accept={ACCEPTED_EXTENSIONS} onChange={handleFilesChosen} class="tw:hidden" />
              <span class="tw:flex tw:h-10 tw:w-10 tw:items-center tw:justify-center tw:rounded-[11px] tw:bg-widget-surface tw:border tw:border-[#DCE5F5] tw:text-widget-primary">
                <UploadIcon />
              </span>
              <span class="tw:text-[13.5px] tw:font-semibold tw:text-[#0C1730]">Drop files here, or browse</span>
              <span class="tw:text-[11.5px] tw:text-[#8A93A3]">PDF, DOCX or JPG · up to 25 MB each</span>
            </label>

            {files.length > 0 && (
              <div class="tw:flex tw:flex-col tw:gap-2">
                {files.map((f, i) => (
                  <div key={i} class="tw:flex tw:items-center tw:gap-[11px] tw:rounded-[9px] tw:border tw:border-[#E9EDF5] tw:bg-[#FBFCFE] tw:px-3 tw:py-[9px]">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#94A0B4" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="tw:shrink-0"><path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v5h5"></path></svg>
                    <span class="tw:min-w-0 tw:flex-1 tw:truncate tw:text-[12.5px] tw:text-[#2B3B57]">{f.name}</span>
                    <span class="tw:shrink-0 tw:inline-flex tw:items-center tw:gap-[6px] tw:text-[11.5px] tw:font-semibold tw:text-widget-success">
                      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>Ready
                    </span>
                    <button type="button" onClick={() => removeFile(i)} aria-label={`Remove ${f.name}`} class="tw:flex tw:h-[26px] tw:w-[26px] tw:shrink-0 tw:items-center tw:justify-center tw:rounded-md tw:border tw:border-widget-border tw:bg-widget-surface tw:text-[#8A93A3] tw:hover:bg-[#FEF3F5] tw:hover:border-[#F5D3DA] tw:hover:text-[#D6224A]">
                      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
                    </button>
                  </div>
                ))}
              </div>
            )}

            <button
              type="button"
              disabled={files.length === 0}
              onClick={() => setPhase("contact")}
              class="tw:h-[42px] tw:w-full tw:rounded-lg tw:border-0 tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:outline-none tw:hover:brightness-110 tw:disabled:cursor-not-allowed"
              style={{ background: files.length === 0 ? "#B9C2D2" : "#0F2450" }}
            >
              {files.length ? `Continue with ${files.length} ${files.length === 1 ? "file" : "files"}` : "Add a file to continue"}
            </button>
          </div>
        )}

        {phase === "contact" && (
          <form onSubmit={handleContactSubmit} class="tw:flex tw:flex-col tw:gap-[14px]">
            <div>
              <div class="tw:text-base tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">Almost there — where should we send your matches?</div>
              <div class="tw:mt-[5px] tw:text-[12.5px] tw:text-widget-ink-faint">We only use this to share your results and follow up if you ask us to.</div>
            </div>
            <div class="tw:grid tw:gap-[10px]" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))" }}>
              <label class="tw:flex tw:flex-col tw:gap-[6px]">
                <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Your name</span>
                <input autofocus value={name} onInput={(e) => setName((e.target as HTMLInputElement).value)} placeholder="Rafi Ahmed" maxLength={255} class={CONTACT_INPUT_CLASSES} />
              </label>
              <label class="tw:flex tw:flex-col tw:gap-[6px]">
                <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Phone</span>
                <div class="tw:flex tw:gap-2">
                  <PhoneCountrySelect value={phoneCountry} onChange={(c) => setPhoneCountry(c.iso2)} />
                  <input type="tel" value={phone} onInput={(e) => setPhone((e.target as HTMLInputElement).value)} placeholder="+880 1XXX XXXXXX" class={`${CONTACT_INPUT_CLASSES} tw:min-w-0 tw:flex-1`} />
                </div>
              </label>
            </div>
            <label class="tw:flex tw:flex-col tw:gap-[6px]">
              <span class="tw:text-[10.5px] tw:font-semibold tw:tracking-[0.09em] tw:uppercase tw:text-widget-ink-subtle">Email address</span>
              <input type="email" value={email} onInput={(e) => setEmail((e.target as HTMLInputElement).value)} placeholder="you@example.com" class={CONTACT_INPUT_CLASSES} />
            </label>
            <button type="submit" class="tw:h-[42px] tw:rounded-lg tw:border-0 tw:bg-widget-navy-deep tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:hover:bg-widget-primary">Upload and analyse</button>
          </form>
        )}

        {phase === "uploading" && (
          <div class="tw:flex tw:flex-1 tw:flex-col tw:items-center tw:justify-center tw:gap-[14px] tw:text-center tw:py-[52px]">
            <span class="tw:inline-block tw:h-9 tw:w-9 tw:rounded-full tw:border-[3px] tw:border-widget-border tw:border-t-widget-primary tw:animate-[spin_0.9s_linear_infinite]" />
            <div>
              <div class="tw:text-[15.5px] tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">Reading your documents…</div>
              <div class="tw:mt-[5px] tw:text-[12.5px] tw:text-widget-ink-faint">Pulling out your major, grades and test scores.</div>
            </div>
          </div>
        )}

        {phase === "review" && form && (
          <form onSubmit={handleReviewSubmit} class="tw:flex tw:flex-col tw:gap-[18px]">
            <div class="tw:flex tw:items-start tw:gap-[11px] tw:rounded-[10px] tw:bg-[#ECF8F3] tw:border tw:border-[#C9E9DC] tw:p-[12px_14px]">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0F7A5A" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" class="tw:shrink-0 tw:mt-px"><path d="M20 6 9 17l-5-5"></path></svg>
              <span class="tw:text-[13px] tw:leading-[1.55] tw:text-[#12604A]">We pulled details out of your documents. Check them over and fill in whatever's missing.</span>
            </div>

            {Object.keys(documentErrors).length > 0 && (
              <div class="tw:rounded-xl tw:border tw:border-widget-error/30 tw:bg-widget-error-bg tw:px-4 tw:py-3 tw:text-xs tw:font-semibold tw:leading-relaxed tw:text-widget-error-tint">
                Some documents couldn&apos;t be processed:{" "}
                {Object.entries(documentErrors)
                  .map(([filename, msg]) => `${filename} (${msg})`)
                  .join("; ")}
              </div>
            )}

            <label ref={(el) => { fieldRefs.current.previous_major = el; }}>
              <FieldLabel source={fieldSources.previous_major}>Previous major / field of study</FieldLabel>
              <input
                maxLength={255}
                value={form.previous_major}
                onInput={(e) => set("previous_major", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.previous_major)}`}
              />
              {formErrors.previous_major && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.previous_major}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.previous_degree_level = el; }}>
              <FieldLabel source={fieldSources.previous_degree_level}>Previous degree level</FieldLabel>
              <input
                maxLength={100}
                value={form.previous_degree_level}
                onInput={(e) => set("previous_degree_level", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.previous_degree_level)}`}
              />
              {formErrors.previous_degree_level && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.previous_degree_level}
                </p>
              )}
            </label>

            <label>
              <FieldLabel>CGPA/GPA scale</FieldLabel>
              <select
                value={form.cgpa_scale}
                onChange={(e) => set("cgpa_scale", Number((e.target as HTMLSelectElement).value) as CgpaScale)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
              >
                {CGPA_SCALES.map((scale) => (
                  <option key={scale} value={scale}>
                    Out of {scale}
                  </option>
                ))}
              </select>
            </label>

            <label ref={(el) => { fieldRefs.current.cgpa = el; }}>
              <FieldLabel source={fieldSources.cgpa}>
                CGPA/GPA (optional if you have a grade descriptor instead)
              </FieldLabel>
              <input
                type="number"
                step={CGPA_STEP}
                value={form.cgpa}
                onInput={(e) => set("cgpa", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.cgpa)}`}
              />
              {formErrors.cgpa && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">{formErrors.cgpa}</p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.grade_descriptor = el; }}>
              <FieldLabel source={fieldSources.grade_descriptor}>
                Grade descriptor (optional if you have a CGPA/GPA instead)
              </FieldLabel>
              <input
                maxLength={255}
                value={form.grade_descriptor}
                onInput={(e) => set("grade_descriptor", (e.target as HTMLInputElement).value)}
                placeholder="e.g. First Class Honours, Distinction"
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.grade_descriptor)}`}
              />
              {formErrors.grade_descriptor && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.grade_descriptor}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.desired_degree_level = el; }}>
              <FieldLabel>Degree level you&apos;re applying for next</FieldLabel>
              <input
                maxLength={100}
                value={form.desired_degree_level}
                onInput={(e) => set("desired_degree_level", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.desired_degree_level)}`}
              />
              {formErrors.desired_degree_level && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.desired_degree_level}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.desired_course = el; }}>
              <FieldLabel>Specific course or program (optional)</FieldLabel>
              <input
                maxLength={255}
                value={form.desired_course}
                onInput={(e) => set("desired_course", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.desired_course)}`}
              />
              {formErrors.desired_course && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.desired_course}
                </p>
              )}
            </label>

            <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
              <input
                type="checkbox"
                checked={form.has_english_test}
                onChange={(e) => set("has_english_test", (e.target as HTMLInputElement).checked)}
                class="tw:h-4 tw:w-4 tw:accent-widget-primary"
              />
              I have an English test score <SourceTag source={fieldSources.english_test} />
            </label>

            {form.has_english_test && (
              <>
                <label>
                  <FieldLabel>Test type</FieldLabel>
                  <select
                    value={form.english_test_type}
                    onChange={(e) =>
                      set("english_test_type", (e.target as HTMLSelectElement).value as ReviewForm["english_test_type"])
                    }
                    class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
                  >
                    <option value="ielts">IELTS</option>
                    <option value="pte">PTE</option>
                    <option value="toefl">TOEFL</option>
                    <option value="other">Other</option>
                  </select>
                </label>
                <label ref={(el) => { fieldRefs.current.english_test_score = el; }}>
                  <FieldLabel>Score</FieldLabel>
                  <input
                    type="number"
                    step={form.english_test_type === "ielts" ? IELTS_SCORE_STEP : "any"}
                    min={(ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ?? ENGLISH_TEST_SCORE_RANGES.ielts).min}
                    max={(ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ?? ENGLISH_TEST_SCORE_RANGES.ielts).max}
                    value={form.english_test_score}
                    onInput={(e) => set("english_test_score", (e.target as HTMLInputElement).value)}
                    class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.english_test_score)}`}
                  />
                  {formErrors.english_test_score && (
                    <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                      {formErrors.english_test_score}
                    </p>
                  )}
                </label>
              </>
            )}
            {!form.has_english_test && (
              <>
                <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
                  <input
                    type="checkbox"
                    checked={form.previous_education_fully_english}
                    onChange={(e) => set("previous_education_fully_english", (e.target as HTMLInputElement).checked)}
                    class="tw:h-4 tw:w-4 tw:accent-widget-primary"
                  />
                  Was your previous degree taught entirely in English?{" "}
                  <SourceTag source={fieldSources.previous_education_fully_english} />
                </label>
                <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
                  <input
                    type="checkbox"
                    checked={form.moi_accepted}
                    onChange={(e) => set("moi_accepted", (e.target as HTMLInputElement).checked)}
                    class="tw:h-4 tw:w-4 tw:accent-widget-primary"
                  />
                  Do you have an accepted Medium of Instruction (MOI) letter?{" "}
                  <SourceTag source={fieldSources.moi_accepted} />
                </label>
              </>
            )}

            <label ref={(el) => { fieldRefs.current.work_experience_years = el; }}>
              <FieldLabel source={fieldSources.work_experience_years}>Years of work experience (optional)</FieldLabel>
              <input
                type="number"
                min={0}
                value={form.work_experience_years}
                onInput={(e) => set("work_experience_years", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.work_experience_years)}`}
              />
              {formErrors.work_experience_years && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.work_experience_years}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.publications_count = el; }}>
              <FieldLabel source={fieldSources.publications_count}>Publications (optional)</FieldLabel>
              <input
                type="number"
                min={0}
                value={form.publications_count}
                onInput={(e) => set("publications_count", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.publications_count)}`}
              />
              {formErrors.publications_count && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.publications_count}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.nationality = el; }}>
              {/* "Country of nationality" not "Nationality" -- validation
                  checks real ISO country names, which don't recognize a
                  demonym adjective ("Bangladeshi"); see steps.ts's
                  nationality step comment for the verified detail. */}
              <FieldLabel source={fieldSources.nationality}>Country of nationality (optional)</FieldLabel>
              <input
                maxLength={100}
                value={form.nationality}
                onInput={(e) => set("nationality", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.nationality)}`}
              />
              {formErrors.nationality && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.nationality}
                </p>
              )}
            </label>

            <label ref={(el) => { fieldRefs.current.current_residence_country = el; }}>
              <FieldLabel source={fieldSources.current_residence_country}>
                Country you currently live in (optional)
              </FieldLabel>
              <input
                maxLength={100}
                value={form.current_residence_country}
                onInput={(e) => set("current_residence_country", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.current_residence_country)}`}
              />
              {formErrors.current_residence_country && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.current_residence_country}
                </p>
              )}
            </label>

            <div ref={(el) => { fieldRefs.current.visa_rejection_history = el; }}>
              <FieldLabel source={fieldSources.visa_rejection_history}>
                Visa rejection history, if any (optional)
              </FieldLabel>
              <TagChipInput
                chips={form.visa_rejection_history}
                onAdd={(token) => addCountryTag("visa_rejection_history", token)}
                onRemove={(i) => removeCountryTag("visa_rejection_history", i)}
                placeholder="Type a country and press Enter..."
                ariaLabel="Visa rejection history"
              />
              {formErrors.visa_rejection_history && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.visa_rejection_history}
                </p>
              )}
            </div>

            <div class="tw:mt-0.5 tw:-mb-0.5 tw:border-t tw:border-white/[0.07]" />
            <p class="tw:text-[11.5px] tw:font-medium tw:leading-[1.6] tw:text-widget-ink/35">
              These last four can&apos;t come from your documents — fill them in if you have a
              preference, or leave them blank.
            </p>

            <label ref={(el) => { fieldRefs.current.budget_annual_gbp = el; }}>
              <FieldLabel>Annual budget in GBP (optional)</FieldLabel>
              <input
                type="number"
                min={0}
                value={form.budget_annual_gbp}
                onInput={(e) => set("budget_annual_gbp", (e.target as HTMLInputElement).value)}
                class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.budget_annual_gbp)}`}
              />
              {formErrors.budget_annual_gbp && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.budget_annual_gbp}
                </p>
              )}
            </label>

            <div ref={(el) => { fieldRefs.current.preferred_countries = el; }}>
              <FieldLabel>Preferred countries (optional)</FieldLabel>
              <TagChipInput
                chips={form.preferred_countries}
                onAdd={(token) => addCountryTag("preferred_countries", token)}
                onRemove={(i) => removeCountryTag("preferred_countries", i)}
                placeholder="Type a country and press Enter..."
                ariaLabel="Preferred countries"
              />
              {formErrors.preferred_countries && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.preferred_countries}
                </p>
              )}
            </div>

            <label>
              <FieldLabel>Preferred intake (optional)</FieldLabel>
              <input
                maxLength={50}
                value={form.intake_preference}
                onInput={(e) => set("intake_preference", (e.target as HTMLInputElement).value)}
                placeholder="e.g. September 2026"
                class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
              />
            </label>

            <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
              <input
                type="checkbox"
                checked={form.scholarship_required}
                onChange={(e) => set("scholarship_required", (e.target as HTMLInputElement).checked)}
                class="tw:h-4 tw:w-4 tw:accent-widget-primary"
              />
              Would you need a scholarship to help fund your studies?
            </label>

            <div ref={(el) => { fieldRefs.current.priority = el; }}>
              <FieldLabel>Would you like a counsellor to reach out to you directly?</FieldLabel>
              <div class="tw:flex tw:gap-2.5">
                <button
                  type="button"
                  onClick={() => set("priority", "high")}
                  class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
                    form.priority === "high"
                      ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-widget-ink"
                      : "tw:border-widget-border tw:bg-[#FBFCFE] tw:text-widget-ink/60"
                  }`}
                >
                  Yes
                </button>
                <button
                  type="button"
                  onClick={() => set("priority", "low")}
                  class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
                    form.priority === "low"
                      ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-widget-ink"
                      : "tw:border-widget-border tw:bg-[#FBFCFE] tw:text-widget-ink/60"
                  }`}
                >
                  No
                </button>
              </div>
              {formErrors.priority && (
                <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                  {formErrors.priority}
                </p>
              )}
            </div>

            <div class="tw:pt-0.5 tw:border-t tw:border-widget-border-subtle"></div>
            <span class="tw:text-xs tw:leading-[1.6] tw:text-[#8A93A3]">The last few can't come from documents — add them if you have a preference, or leave them blank.</span>
            <button
              type="submit"
              class="tw:h-[42px] tw:w-full tw:rounded-lg tw:border-0 tw:bg-widget-navy-deep tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:hover:bg-widget-primary"
            >
              Submit and see my matches
            </button>
          </form>
        )}

        {phase === "submitting" && (
          <div class="tw:flex tw:flex-1 tw:flex-col tw:items-center tw:justify-center tw:gap-[14px] tw:text-center tw:py-[52px]">
            <span class="tw:inline-block tw:h-9 tw:w-9 tw:rounded-full tw:border-[3px] tw:border-widget-border tw:border-t-widget-primary tw:animate-[spin_0.9s_linear_infinite]" />
            <div>
              <div class="tw:text-[15.5px] tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">Submitting your details…</div>
            </div>
          </div>
        )}

        {phase === "error" && (
          <div class="tw:rounded-[10px] tw:border tw:border-widget-error/25 tw:bg-widget-error-bg tw:px-[14px] tw:py-3.5 tw:text-[13px] tw:font-medium tw:leading-[1.55] tw:text-widget-error-tint">
            Something went wrong: {error}
          </div>
        )}

        {phase === "result" && result && (
          <>
            <div class="tw:flex tw:flex-col tw:items-center tw:gap-3 tw:text-center tw:py-[46px] tw:px-[22px]">
              <span class="tw:flex tw:h-[46px] tw:w-[46px] tw:items-center tw:justify-center tw:rounded-full tw:bg-[#ECF8F3] tw:text-widget-success">
                <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
              </span>
              <div class="tw:text-[18px] tw:font-bold tw:tracking-[-0.025em] tw:text-[#0C1730]">You're all set.</div>
              <p class="tw:max-w-[40ch] tw:text-[13.5px] tw:leading-[1.6] tw:text-widget-ink-muted tw:text-pretty">Your matches are ready — just wait a minitue to get the results.</p>
              <button type="button" onClick={onBack} class="tw:mt-[6px] tw:h-[38px] tw:rounded-lg tw:border tw:border-widget-border tw:bg-widget-surface tw:px-4 tw:text-[13px] tw:font-semibold tw:text-widget-ink-nav tw:hover:bg-[#F1F3F8] tw:hover:text-widget-ink">Back to start</button>
            </div>
            <div class="tw:rounded-2xl tw:bg-[#FBFCFE] tw:px-[18px] tw:py-3.5 tw:text-[13.5px] tw:text-widget-ink">
              <ClassificationResult result={result} />
              {result.status === "classified" && (
                <MatchResults
                  loading={matchLoading}
                  result={matchResult}
                  error={matchError}
                  onRetry={() => matchPayload && void runMatchSearch(matchPayload)}
                  submissionId={matchPayload?.submission_id}
                  onUnlocked={setMatchResult}
                />
              )}
            </div>
          </>
        )}
      </div>
    </WidgetShell>
  );
}
