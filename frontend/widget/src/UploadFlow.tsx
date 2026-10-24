import { useEffect, useRef, useState } from "preact/hooks";
import {
  reviewSubmission,
  searchMatchesWithRetry,
  submitDocuments,
  type FieldSourceInfo,
  type MatchResult,
  type ReviewSubmissionRequest,
  type StudentProfilePayload,
  type WidgetSubmissionResponse,
} from "./api";
import { validateCountryList, validateSingleCountry } from "./countries";
import { PHONE_COUNTRIES } from "./phoneCountries";
import { initialReviewForm, type ReviewForm } from "./reviewForm";
import { ENGLISH_TEST_SCORE_RANGES } from "./steps";
import { MAX_TOTAL_UPLOAD_BYTES, UploadFilesStep, isAcceptedUpload } from "./UploadFilesStep";
import { UploadContactStep } from "./UploadContactStep";
import { UploadReviewStep } from "./UploadReviewStep";
import { UploadResultStep } from "./UploadResultStep";
import { WidgetShell } from "./WidgetShell";

type Phase = "files" | "contact" | "uploading" | "review" | "submitting" | "result" | "error";

// Mechanical translation of the old nested-ternary title/subtitle logic into
// a lookup table -- every phase keeps exactly the fallback text it always
// had (files/submitting/error weren't distinct cases in the old ternaries,
// so they share "Upload documents" / "PDF or DOCX" here too).
const PHASE_TITLES: Record<Phase, string> = {
  files: "Upload documents",
  contact: "Upload documents",
  uploading: "Analysing",
  review: "Review your details",
  submitting: "Upload documents",
  result: "All done",
  error: "Upload documents",
};
const PHASE_SUBTITLES: Record<Phase, string> = {
  files: "PDF or DOCX",
  contact: "Last step before we analyse",
  uploading: "This usually takes a few seconds",
  review: "Everything here is editable before you submit",
  submitting: "PDF or DOCX",
  result: "We'll be in touch shortly",
  error: "PDF or DOCX",
};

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

export function UploadFlow({
  onBack,
  onTerminalChange,
}: {
  onBack: () => void;
  // Same reasoning as ChatFlow's own onTerminalChange -- see its comment.
  onTerminalChange?: (terminal: boolean) => void;
}) {
  const [phase, setPhase] = useState<Phase>("files");

  useEffect(() => {
    onTerminalChange?.(phase === "result" || phase === "error");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  const [files, setFiles] = useState<File[]>([]);
  const [skippedFiles, setSkippedFiles] = useState<string[]>([]);
  const [overLimitFiles, setOverLimitFiles] = useState<string[]>([]);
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
    // the 25 MB limit is on the total across all files, so each new file is
    // admitted only while the running total still fits
    let runningTotal = files.reduce((sum, f) => sum + f.size, 0);
    const admitted: File[] = [];
    const overLimit: string[] = [];
    for (const file of picked.filter(isAcceptedUpload)) {
      if (runningTotal + file.size > MAX_TOTAL_UPLOAD_BYTES) {
        overLimit.push(file.name);
      } else {
        admitted.push(file);
        runningTotal += file.size;
      }
    }
    setFiles((prev) => [...prev, ...admitted]);
    setSkippedFiles(picked.filter((f) => !isAcceptedUpload(f)).map((f) => f.name));
    setOverLimitFiles(overLimit);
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
      title={PHASE_TITLES[phase]}
      subtitle={PHASE_SUBTITLES[phase]}
    >
      {/* min-w-0 (2026-10 real fix, same as ChatTranscript's own): a flex
          item's default min-width:auto let this region demand more width
          than a narrow viewport actually had instead of shrinking to fit. */}
      <div class="tw:min-h-0 tw:min-w-0 tw:flex-1 tw:overflow-y-auto tw:px-[18px] tw:py-5">
        {phase === "files" && (
          <UploadFilesStep
            files={files}
            skippedFiles={skippedFiles}
            overLimitFiles={overLimitFiles}
            onFilesChosen={handleFilesChosen}
            onRemoveFile={removeFile}
            onContinue={() => setPhase("contact")}
          />
        )}

        {phase === "contact" && (
          <UploadContactStep
            name={name}
            onNameChange={setName}
            email={email}
            onEmailChange={setEmail}
            phone={phone}
            onPhoneChange={setPhone}
            phoneCountry={phoneCountry}
            onPhoneCountryChange={setPhoneCountry}
            error={contactError}
            onSubmit={handleContactSubmit}
          />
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
          <UploadReviewStep
            form={form}
            formErrors={formErrors}
            fieldSources={fieldSources}
            documentErrors={documentErrors}
            fieldRefs={fieldRefs}
            set={set}
            addCountryTag={addCountryTag}
            removeCountryTag={removeCountryTag}
            onSubmit={handleReviewSubmit}
          />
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
          <UploadResultStep
            result={result}
            matchResult={matchResult}
            matchLoading={matchLoading}
            matchError={matchError}
            matchPayload={matchPayload}
            onRetry={() => matchPayload && void runMatchSearch(matchPayload)}
            onBack={onBack}
          />
        )}
      </div>
    </WidgetShell>
  );
}
