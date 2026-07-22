import { useState } from "preact/hooks";
import {
  CGPA_SCALES,
  reviewSubmission,
  submitDocuments,
  type CgpaScale,
  type ExtractedFieldsResponse,
  type FieldSourceInfo,
  type ReviewSubmissionRequest,
  type WidgetSubmissionResponse,
} from "./api";
import { ClassificationResult } from "./ClassificationResult";
import { validateCountryList } from "./countries";
import { CGPA_STEP, ENGLISH_TEST_SCORE_RANGES, IELTS_SCORE_STEP } from "./steps";

type Phase = "files" | "contact" | "uploading" | "review" | "submitting" | "result" | "error";

const ACCEPTED_EXTENSIONS = ".pdf,.docx,.txt";

// Mirrors the review-modal source-tag pattern from the admin panel
// (frontend/admin/src/app/alumni/page.tsx's FieldSourceTag) but
// simplified for a student: just the filename(s), a warning style when
// sources disagreed. No per-source upload_id, no click-through -- a
// student has no use for that level of detail.
function SourceTag({ source }: { source?: FieldSourceInfo }) {
  if (!source || source.filenames.length === 0) return null;
  const filenames = source.filenames.join(", ");
  return (
    <span
      class={`sgw-source-tag${source.conflicting ? " sgw-source-tag-conflict" : ""}`}
      title={source.conflicting ? `Sources disagree: ${filenames}` : filenames}
    >
      {source.conflicting ? "⚠ " : ""}
      {filenames}
    </span>
  );
}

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
  visa_rejection_history: string;
  budget_annual_gbp: string;
  preferred_countries: string;
  intake_preference: string;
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
    visa_rejection_history: extracted.visa_rejection_history.join(", "),
    budget_annual_gbp: "",
    preferred_countries: "",
    intake_preference: "",
  };
}

export function UploadFlow({ onBack }: { onBack: () => void }) {
  const [phase, setPhase] = useState<Phase>("files");
  const [files, setFiles] = useState<File[]>([]);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [consent, setConsent] = useState(false);
  const [contactError, setContactError] = useState<string | null>(null);

  const [submissionId, setSubmissionId] = useState<string | null>(null);
  const [fieldSources, setFieldSources] = useState<Record<string, FieldSourceInfo>>({});
  const [documentErrors, setDocumentErrors] = useState<Record<string, string>>({});
  const [form, setForm] = useState<ReviewForm | null>(null);
  const [formErrors, setFormErrors] = useState<Record<string, string>>({});

  const [result, setResult] = useState<WidgetSubmissionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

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
    if (/[a-zA-Z]/.test(trimmedPhone) || trimmedPhone.replace(/\D/g, "").length < 7) {
      setContactError("Please enter a valid phone number (at least 7 digits, no letters).");
      return;
    }
    setContactError(null);
    setPhase("uploading");
    void doUpload(trimmedName, trimmedEmail, trimmedPhone);
  }

  async function doUpload(uploadName: string, uploadEmail: string, uploadPhone: string) {
    try {
      const response = await submitDocuments(files, {
        name: uploadName,
        email: uploadEmail,
        phone: uploadPhone,
        consent_to_contact: consent,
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

    let visaCountries: string[] = [];
    if (form.visa_rejection_history.trim()) {
      const parsed = validateCountryList(form.visa_rejection_history);
      if (!parsed.ok) {
        errors.visa_rejection_history = `Not a recognized country: ${parsed.invalidTokens.join(", ")}`;
      } else {
        visaCountries = parsed.names;
      }
    }

    let budgetNum: number | null = null;
    if (form.budget_annual_gbp.trim() !== "") {
      budgetNum = Number(form.budget_annual_gbp);
      if (Number.isNaN(budgetNum) || budgetNum < 0) {
        errors.budget_annual_gbp = "Please enter a number.";
      }
    }

    let preferredCountries: string[] = [];
    if (form.preferred_countries.trim()) {
      const parsed = validateCountryList(form.preferred_countries);
      if (!parsed.ok) {
        errors.preferred_countries = `Not a recognized country: ${parsed.invalidTokens.join(", ")}`;
      } else {
        preferredCountries = parsed.names;
      }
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
    });
  }

  async function doFinalize(payload: ReviewSubmissionRequest) {
    try {
      const response = await reviewSubmission(submissionId!, payload);
      setResult(response);
      setPhase("result");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      setPhase("error");
    }
  }

  return (
    <div class="sgw-widget">
      <div class="sgw-upload-header">
        <button type="button" class="sgw-back-link" onClick={onBack}>
          ‹ Back
        </button>
      </div>

      <div class="sgw-upload-body">
        {phase === "files" && (
          <>
            <p>
              Upload your transcript, certificate, CV, IELTS score report, or similar documents --
              we'll pull your details out automatically so you don't have to type them in.
            </p>
            <input
              type="file"
              multiple
              accept={ACCEPTED_EXTENSIONS}
              onChange={handleFilesChosen}
            />
            {files.length > 0 && (
              <ul class="sgw-file-list">
                {files.map((f, i) => (
                  <li key={i}>
                    {f.name}
                    <button type="button" onClick={() => removeFile(i)} aria-label={`Remove ${f.name}`}>
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <button type="button" disabled={files.length === 0} onClick={() => setPhase("contact")}>
              Continue
            </button>
          </>
        )}

        {phase === "contact" && (
          <form onSubmit={handleContactSubmit}>
            <p>Almost there -- who should we send your results to?</p>
            <input
              autofocus
              value={name}
              onInput={(e) => setName((e.target as HTMLInputElement).value)}
              placeholder="Your name"
              maxLength={255}
            />
            <input
              type="email"
              value={email}
              onInput={(e) => setEmail((e.target as HTMLInputElement).value)}
              placeholder="Email address"
            />
            <input
              type="tel"
              value={phone}
              onInput={(e) => setPhone((e.target as HTMLInputElement).value)}
              placeholder="Phone number"
            />
            <label class="sgw-consent-row">
              <input
                type="checkbox"
                checked={consent}
                onChange={(e) => setConsent((e.target as HTMLInputElement).checked)}
              />
              I'd like a counsellor to reach out to me directly
            </label>
            <p class="sgw-consent-hint">
              Optional -- leaving this unchecked doesn't block anything; we'll still process
              your documents and show you your results either way.
            </p>
            {contactError && <p class="sgw-input-error">{contactError}</p>}
            <button type="submit">Upload documents</button>
          </form>
        )}

        {phase === "uploading" && (
          <p>Analyzing your documents... this can take a moment.</p>
        )}

        {phase === "review" && form && (
          <form onSubmit={handleReviewSubmit} class="sgw-review-form">
            <p>Here's what we found -- please check it over and fill in anything missing.</p>

            {Object.keys(documentErrors).length > 0 && (
              <p class="sgw-input-error">
                Some documents couldn't be processed:{" "}
                {Object.entries(documentErrors)
                  .map(([filename, msg]) => `${filename} (${msg})`)
                  .join("; ")}
              </p>
            )}

            <label>
              Previous major / field of study <SourceTag source={fieldSources.previous_major} />
              <input
                maxLength={255}
                value={form.previous_major}
                onInput={(e) => set("previous_major", (e.target as HTMLInputElement).value)}
              />
              {formErrors.previous_major && <p class="sgw-input-error">{formErrors.previous_major}</p>}
            </label>

            <label>
              Previous degree level <SourceTag source={fieldSources.previous_degree_level} />
              <input
                maxLength={100}
                value={form.previous_degree_level}
                onInput={(e) => set("previous_degree_level", (e.target as HTMLInputElement).value)}
              />
              {formErrors.previous_degree_level && (
                <p class="sgw-input-error">{formErrors.previous_degree_level}</p>
              )}
            </label>

            <label>
              CGPA/GPA scale
              <select
                value={form.cgpa_scale}
                onChange={(e) =>
                  set("cgpa_scale", Number((e.target as HTMLSelectElement).value) as CgpaScale)
                }
              >
                {CGPA_SCALES.map((scale) => (
                  <option key={scale} value={scale}>
                    Out of {scale}
                  </option>
                ))}
              </select>
            </label>

            <label>
              CGPA/GPA (optional if you have a grade descriptor instead){" "}
              <SourceTag source={fieldSources.cgpa} />
              <input
                type="number"
                step={CGPA_STEP}
                value={form.cgpa}
                onInput={(e) => set("cgpa", (e.target as HTMLInputElement).value)}
              />
              {formErrors.cgpa && <p class="sgw-input-error">{formErrors.cgpa}</p>}
            </label>

            <label>
              Grade descriptor (optional if you have a CGPA/GPA instead){" "}
              <SourceTag source={fieldSources.grade_descriptor} />
              <input
                maxLength={255}
                value={form.grade_descriptor}
                onInput={(e) => set("grade_descriptor", (e.target as HTMLInputElement).value)}
                placeholder="e.g. First Class Honours, Distinction"
              />
              {formErrors.grade_descriptor && (
                <p class="sgw-input-error">{formErrors.grade_descriptor}</p>
              )}
            </label>

            <label>
              Degree level you're applying for next
              <input
                maxLength={100}
                value={form.desired_degree_level}
                onInput={(e) => set("desired_degree_level", (e.target as HTMLInputElement).value)}
              />
              {formErrors.desired_degree_level && (
                <p class="sgw-input-error">{formErrors.desired_degree_level}</p>
              )}
            </label>

            <label>
              Specific course or program (optional)
              <input
                maxLength={255}
                value={form.desired_course}
                onInput={(e) => set("desired_course", (e.target as HTMLInputElement).value)}
              />
              {formErrors.desired_course && <p class="sgw-input-error">{formErrors.desired_course}</p>}
            </label>

            <label class="sgw-consent-row">
              <input
                type="checkbox"
                checked={form.has_english_test}
                onChange={(e) => set("has_english_test", (e.target as HTMLInputElement).checked)}
              />
              I have an English test score <SourceTag source={fieldSources.english_test} />
            </label>
            {form.has_english_test && (
              <>
                <label>
                  Test type
                  <select
                    value={form.english_test_type}
                    onChange={(e) =>
                      set(
                        "english_test_type",
                        (e.target as HTMLSelectElement).value as ReviewForm["english_test_type"],
                      )
                    }
                  >
                    <option value="ielts">IELTS</option>
                    <option value="pte">PTE</option>
                    <option value="toefl">TOEFL</option>
                    <option value="other">Other</option>
                  </select>
                </label>
                <label>
                  Score
                  <input
                    type="number"
                    step={form.english_test_type === "ielts" ? IELTS_SCORE_STEP : "any"}
                    min={
                      (ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ??
                        ENGLISH_TEST_SCORE_RANGES.ielts).min
                    }
                    max={
                      (ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ??
                        ENGLISH_TEST_SCORE_RANGES.ielts).max
                    }
                    value={form.english_test_score}
                    onInput={(e) => set("english_test_score", (e.target as HTMLInputElement).value)}
                  />
                  {formErrors.english_test_score && (
                    <p class="sgw-input-error">{formErrors.english_test_score}</p>
                  )}
                </label>
              </>
            )}
            {!form.has_english_test && (
              <>
                <label class="sgw-consent-row">
                  <input
                    type="checkbox"
                    checked={form.previous_education_fully_english}
                    onChange={(e) =>
                      set(
                        "previous_education_fully_english",
                        (e.target as HTMLInputElement).checked,
                      )
                    }
                  />
                  Was your previous degree taught entirely in English?{" "}
                  <SourceTag source={fieldSources.previous_education_fully_english} />
                </label>
                <label class="sgw-consent-row">
                  <input
                    type="checkbox"
                    checked={form.moi_accepted}
                    onChange={(e) => set("moi_accepted", (e.target as HTMLInputElement).checked)}
                  />
                  Do you have an accepted Medium of Instruction (MOI) letter?{" "}
                  <SourceTag source={fieldSources.moi_accepted} />
                </label>
              </>
            )}

            <label>
              Years of work experience (optional) <SourceTag source={fieldSources.work_experience_years} />
              <input
                type="number"
                min={0}
                value={form.work_experience_years}
                onInput={(e) => set("work_experience_years", (e.target as HTMLInputElement).value)}
              />
              {formErrors.work_experience_years && (
                <p class="sgw-input-error">{formErrors.work_experience_years}</p>
              )}
            </label>

            <label>
              Publications (optional) <SourceTag source={fieldSources.publications_count} />
              <input
                type="number"
                min={0}
                value={form.publications_count}
                onInput={(e) => set("publications_count", (e.target as HTMLInputElement).value)}
              />
              {formErrors.publications_count && (
                <p class="sgw-input-error">{formErrors.publications_count}</p>
              )}
            </label>

            <label>
              Visa rejection history, if any (comma-separated countries, optional){" "}
              <SourceTag source={fieldSources.visa_rejection_history} />
              <input
                value={form.visa_rejection_history}
                onInput={(e) =>
                  set("visa_rejection_history", (e.target as HTMLInputElement).value)
                }
                placeholder="e.g. Australia, Canada"
              />
              {formErrors.visa_rejection_history && (
                <p class="sgw-input-error">{formErrors.visa_rejection_history}</p>
              )}
            </label>

            <hr />
            <p class="sgw-consent-hint">
              These last three can't come from your documents -- fill them in if you have a
              preference, or leave them blank.
            </p>

            <label>
              Annual budget in GBP (optional)
              <input
                type="number"
                min={0}
                value={form.budget_annual_gbp}
                onInput={(e) => set("budget_annual_gbp", (e.target as HTMLInputElement).value)}
              />
              {formErrors.budget_annual_gbp && (
                <p class="sgw-input-error">{formErrors.budget_annual_gbp}</p>
              )}
            </label>

            <label>
              Preferred countries (comma-separated, optional)
              <input
                value={form.preferred_countries}
                onInput={(e) => set("preferred_countries", (e.target as HTMLInputElement).value)}
                placeholder="e.g. United Kingdom, Canada"
              />
              {formErrors.preferred_countries && (
                <p class="sgw-input-error">{formErrors.preferred_countries}</p>
              )}
            </label>

            <label>
              Preferred intake (optional)
              <input
                maxLength={50}
                value={form.intake_preference}
                onInput={(e) => set("intake_preference", (e.target as HTMLInputElement).value)}
                placeholder="e.g. September 2026"
              />
            </label>

            <button type="submit">Submit</button>
          </form>
        )}

        {phase === "submitting" && <p>One moment...</p>}

        {phase === "error" && (
          <p class="sgw-input-error">Something went wrong: {error}</p>
        )}

        {phase === "result" && result && (
          <div class="sgw-bubble sgw-bubble-bot">
            <ClassificationResult result={result} />
          </div>
        )}
      </div>
    </div>
  );
}
