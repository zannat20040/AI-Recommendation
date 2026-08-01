import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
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
      class="tw:h-10 tw:w-10 tw:animate-[spin_0.9s_linear_infinite] tw:rounded-full tw:border-[3px] tw:border-widget-primary/20 tw:border-t-widget-primary"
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
    ? "tw:border-widget-conflict/35 tw:bg-widget-conflict/14 tw:text-widget-conflict"
    : "tw:border-widget-brand/32 tw:bg-widget-brand/14 tw:font-mono tw:text-widget-brand-tint";
  return (
    <span
      title={source.conflicting ? `Sources disagree: ${filenames}` : filenames}
      class={`tw:max-w-[220px] tw:truncate tw:rounded-full tw:border tw:px-2.5 tw:py-[3px] tw:text-[10.5px] tw:font-bold ${cls}`}
    >
      {source.conflicting ? "⚠ " : ""}
      {filenames}
    </span>
  );
}

function FieldLabel({ children, source }: { children: ComponentChildren; source?: FieldSourceInfo }) {
  return (
    <div class="tw:mb-2 tw:flex tw:flex-wrap tw:items-center tw:gap-2">
      <span class="tw:text-[12.5px] tw:font-bold tw:text-white">{children}</span>
      <SourceTag source={source} />
    </div>
  );
}

const FIELD_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:rounded-[10px] tw:border tw:bg-widget-paper tw:px-3.5 tw:py-3 tw:text-[13.5px] tw:text-white tw:outline-none tw:focus-visible:border-widget-primary";

function borderClass(hasError: boolean): string {
  return hasError ? "tw:border-widget-error/50" : "tw:border-white/10";
}

// Contact phase (name/email/phone) uses a slightly larger radius/padding
// than the review screen's fields per the reference design -- its own
// constant rather than reusing FIELD_INPUT_CLASSES, since that one matches
// the review screen's inputs exactly (10px radius, 14px/12px padding) and
// isn't meant to double as the contact screen's (11px radius, 16px/13px).
const CONTACT_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:rounded-[11px] tw:border tw:border-white/10 tw:bg-widget-paper tw:px-4 tw:py-[13px] tw:text-[13.5px] tw:text-white tw:outline-none tw:focus-visible:border-widget-primary";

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
    <WidgetShell onBack={onBack}>
      <div
        class={
          // Fills whatever height WidgetShell has available (matching
          // ChatFlow's message area) instead of a fixed vh cap, so the card
          // always occupies the full viewport rather than shrink-wrapping
          // to whichever phase's content is shortest. Review keeps its own
          // tighter padding (22px/24px vs the other phases' 26px/24px) --
          // it's the one screen dense enough to want less breathing room.
          phase === "review"
            ? "tw:min-h-0 tw:flex-1 tw:overflow-y-auto tw:px-6 tw:py-5.5"
            : "tw:min-h-0 tw:flex-1 tw:overflow-y-auto tw:px-6 tw:py-6.5"
        }
      >
        {phase === "files" && (
          <>
            <p class="tw:mb-4.5 tw:text-[14.5px] tw:font-semibold tw:leading-[1.6] tw:text-white">
              Upload your transcript, certificate, CV, IELTS score report, or similar documents —
              we&apos;ll pull your details out automatically so you don&apos;t have to type them in.
            </p>
            <label class="tw:mb-4 tw:flex tw:cursor-pointer tw:flex-col tw:items-center tw:gap-2.5 tw:rounded-2xl tw:border-[1.5px] tw:border-dashed tw:border-widget-brand/35 tw:bg-widget-brand/5 tw:px-5 tw:py-8 tw:text-center tw:hover:border-widget-brand/55 tw:hover:bg-widget-brand/9">
              <input type="file" multiple accept={ACCEPTED_EXTENSIONS} onChange={handleFilesChosen} class="tw:hidden" />
              <span class="tw:flex tw:h-11 tw:w-11 tw:items-center tw:justify-center tw:rounded-[13px] tw:bg-widget-brand/16 tw:text-widget-brand-tint">
                <UploadIcon />
              </span>
              <span class="tw:font-outfit tw:text-sm tw:font-bold tw:text-white">
                Drop files here, or <span class="tw:text-widget-brand-tint">browse</span>
              </span>
              <span class="tw:text-[11.5px] tw:font-medium tw:text-white/35">
                PDF, DOCX, JPG — up to 25MB each
              </span>
            </label>
            {files.length > 0 && (
              <div class="tw:mb-5 tw:flex tw:flex-col tw:gap-2">
                {files.map((f, i) => (
                  <div
                    key={i}
                    class="tw:flex tw:items-center tw:justify-between tw:gap-2.5 tw:rounded-[10px] tw:border tw:border-white/[0.06] tw:bg-widget-paper tw:px-3.5 tw:py-2.5"
                  >
                    <span class="tw:truncate tw:text-[12.5px] tw:font-medium tw:text-white/70">{f.name}</span>
                    <button
                      type="button"
                      onClick={() => removeFile(i)}
                      aria-label={`Remove ${f.name}`}
                      class="tw:flex tw:h-5 tw:w-5 tw:shrink-0 tw:items-center tw:justify-center tw:rounded-full tw:text-widget-error tw:outline-none tw:hover:bg-widget-error-bg"
                    >
                      <RemoveIcon />
                    </button>
                  </div>
                ))}
              </div>
            )}
            <button
              type="button"
              disabled={files.length === 0}
              onClick={() => setPhase("contact")}
              class="tw:w-full tw:rounded-xl tw:py-[13px] tw:text-sm tw:font-bold tw:text-white tw:outline-none tw:disabled:cursor-not-allowed"
              style={{ background: files.length === 0 ? "rgba(105,108,255,0.4)" : "#696CFF" }}
            >
              Continue
            </button>
          </>
        )}

        {phase === "contact" && (
          <form onSubmit={handleContactSubmit}>
            <p class="tw:mb-4.5 tw:font-outfit tw:text-[17px] tw:font-bold tw:text-white">
              Almost there — who should we send your results to?
            </p>
            <div class="tw:mb-4 tw:flex tw:flex-col tw:gap-3">
              <input
                autofocus
                value={name}
                onInput={(e) => setName((e.target as HTMLInputElement).value)}
                placeholder="Your name"
                maxLength={255}
                class={CONTACT_INPUT_CLASSES}
              />
              <input
                type="email"
                value={email}
                onInput={(e) => setEmail((e.target as HTMLInputElement).value)}
                placeholder="Email address"
                class={CONTACT_INPUT_CLASSES}
              />
              <div class="tw:flex tw:gap-2">
                <PhoneCountrySelect value={phoneCountry} onChange={(c) => setPhoneCountry(c.iso2)} />
                <input
                  type="tel"
                  value={phone}
                  onInput={(e) => setPhone((e.target as HTMLInputElement).value)}
                  placeholder="Phone number"
                  class={`${CONTACT_INPUT_CLASSES} tw:min-w-0 tw:flex-1`}
                />
              </div>
            </div>
            {contactError && (
              <p class="tw:mb-3 tw:text-xs tw:font-semibold tw:text-widget-error-tint">{contactError}</p>
            )}
            <button
              type="submit"
              class="tw:w-full tw:rounded-xl tw:bg-widget-primary tw:py-[13px] tw:text-sm tw:font-bold tw:text-white tw:outline-none tw:hover:bg-widget-primary-hover"
            >
              Upload documents
            </button>
          </form>
        )}

        {phase === "uploading" && (
          <div class="tw:flex tw:h-full tw:flex-col tw:items-center tw:justify-center tw:gap-5 tw:text-center">
            <Spinner />
            <p class="tw:text-[14.5px] tw:font-semibold tw:text-white">
              Analyzing your documents...
            </p>
            <p class="tw:text-[13px] tw:font-medium tw:text-white/50">
              This can take a few minutes for larger files -- please don&apos;t close this window.
            </p>
          </div>
        )}

        {phase === "review" && form && (
          <form onSubmit={handleReviewSubmit} class="tw:flex tw:flex-col tw:gap-5">
            <p class="tw:font-outfit tw:text-base tw:font-bold tw:leading-[1.5] tw:text-white">
              Here&apos;s what we found — please check it over and fill in anything missing.
            </p>

            {Object.keys(documentErrors).length > 0 && (
              <div class="tw:rounded-xl tw:border tw:border-widget-error/30 tw:bg-widget-error-bg tw:px-4 tw:py-3 tw:text-xs tw:font-semibold tw:leading-relaxed tw:text-widget-error-tint">
                Some documents couldn&apos;t be processed:{" "}
                {Object.entries(documentErrors)
                  .map(([filename, msg]) => `${filename} (${msg})`)
                  .join("; ")}
              </div>
            )}

            <label>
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

            <label>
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

            <label>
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

            <label>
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

            <label>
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

            <label>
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

            <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-white/70">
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
                <label>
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
                <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-white/70">
                  <input
                    type="checkbox"
                    checked={form.previous_education_fully_english}
                    onChange={(e) => set("previous_education_fully_english", (e.target as HTMLInputElement).checked)}
                    class="tw:h-4 tw:w-4 tw:accent-widget-primary"
                  />
                  Was your previous degree taught entirely in English?{" "}
                  <SourceTag source={fieldSources.previous_education_fully_english} />
                </label>
                <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-white/70">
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

            <label>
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

            <label>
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

            <label>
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

            <label>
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

            <div>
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
            <p class="tw:text-[11.5px] tw:font-medium tw:leading-[1.6] tw:text-white/35">
              These last four can&apos;t come from your documents — fill them in if you have a
              preference, or leave them blank.
            </p>

            <label>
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

            <div>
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

            <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-white/70">
              <input
                type="checkbox"
                checked={form.scholarship_required}
                onChange={(e) => set("scholarship_required", (e.target as HTMLInputElement).checked)}
                class="tw:h-4 tw:w-4 tw:accent-widget-primary"
              />
              Would you need a scholarship to help fund your studies?
            </label>

            <div>
              <FieldLabel>Would you like a counsellor to reach out to you directly?</FieldLabel>
              <div class="tw:flex tw:gap-2.5">
                <button
                  type="button"
                  onClick={() => set("priority", "high")}
                  class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
                    form.priority === "high"
                      ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-white"
                      : "tw:border-white/10 tw:bg-widget-paper tw:text-white/60"
                  }`}
                >
                  Yes
                </button>
                <button
                  type="button"
                  onClick={() => set("priority", "low")}
                  class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
                    form.priority === "low"
                      ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-white"
                      : "tw:border-white/10 tw:bg-widget-paper tw:text-white/60"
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

            <button
              type="submit"
              class="tw:w-full tw:rounded-xl tw:bg-widget-primary tw:py-[13px] tw:text-sm tw:font-bold tw:text-white tw:outline-none tw:hover:bg-widget-primary-hover"
            >
              Submit
            </button>
          </form>
        )}

        {phase === "submitting" && (
          <div class="tw:flex tw:h-full tw:flex-col tw:items-center tw:justify-center tw:gap-5 tw:text-center">
            <Spinner />
            <p class="tw:text-[14.5px] tw:font-semibold tw:text-white">One moment...</p>
          </div>
        )}

        {phase === "error" && (
          <div class="tw:rounded-2xl tw:border tw:border-widget-error/25 tw:bg-widget-error-bg tw:px-4 tw:py-3.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-widget-error-tint">
            Something went wrong: {error}
          </div>
        )}

        {phase === "result" && result && (
          <div class="tw:rounded-2xl tw:bg-widget-paper tw:px-4 tw:py-3.5 tw:text-[13.5px] tw:text-widget-ink/85">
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
        )}
      </div>
    </WidgetShell>
  );
}
