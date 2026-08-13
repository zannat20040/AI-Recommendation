import * as v from "valibot";

export const EnglishTestSchema = v.object({
  test_type: v.picklist(["ielts", "pte", "toefl", "other"]),
  score: v.pipe(v.number(), v.gtValue(0)),
});
export type EnglishTest = v.InferOutput<typeof EnglishTestSchema>;

export const WorkExperienceSchema = v.object({
  years: v.pipe(v.number(), v.minValue(0)),
  field: v.optional(v.nullable(v.string())),
  publications_count: v.pipe(v.number(), v.minValue(0)),
});
export type WorkExperience = v.InferOutput<typeof WorkExperienceSchema>;

export const CGPA_SCALES = [4, 5, 10, 100] as const;
export type CgpaScale = (typeof CGPA_SCALES)[number];

export type StudentProfilePayload = {
  name: string;
  email: string;
  phone: string;
  previous_major: string;
  previous_degree_level: string;
  // optional: a qualitative-only grading system (UK Honours classes,
  // Masters Distinction/Merit/Pass) has no numeric CGPA at all -- the
  // backend requires cgpa OR grade_descriptor, not both.
  cgpa: number | null;
  grade_descriptor?: string | null;
  cgpa_scale: CgpaScale;
  desired_degree_level: string;
  desired_course?: string | null;
  preferred_countries: string[];
  budget_annual_gbp?: number | null;
  intake_preference?: string | null;
  english_test?: EnglishTest | null;
  previous_education_fully_english: boolean;
  moi_accepted: boolean;
  visa_rejection_history: string[];
  work_experience?: WorkExperience | null;
  // Country of origin/passport nationality, and where the applicant
  // currently lives -- distinct concepts (roadmap.md 9.8, widget collection
  // un-deferred 2026-07-28). Not read by any category evaluator.
  nationality?: string | null;
  current_residence_country?: string | null;
  // Whether the student would need a scholarship to fund their studies --
  // distinct from (and unrelated to) alumni_got_scholarship, which is an
  // alumni's real OUTCOME rather than a live student's stated need.
  // Context-only for the matching engine's reasoning call, never read by
  // classify_profile().
  scholarship_required?: boolean | null;
  // Admin lead-visibility Phase 1 (2026-07-31): correlates a real
  // /matching/search call back to the same real student_submissions row
  // Stage 1 already persisted. The widget sets this from
  // WidgetSubmissionResponse's own submission_id (chat flow) or the
  // upload-flow's already-known submissionId -- never typed/sent by the
  // student directly. Purely a persistence-correlation detail, zero
  // effect on classification or matching itself.
  submission_id?: string | null;
  // Mandatory admin-triage signal (2026-08-01): "Would you like a
  // counsellor to reach out to you directly?", asked as the last question
  // in both flows. Distinct from consent_to_contact (upload flow's
  // optional contact-screen checkbox) -- this drives /leads page priority,
  // never read by classify_profile()/check_minimum_threshold().
  priority: "high" | "low";
};

const CategoryLetterSchema = v.picklist(["A", "B", "C", "D"]);

const CategoryAResultSchema = v.object({ applies: v.boolean() });

const CategoryBResultSchema = v.object({
  applies: v.boolean(),
  resolution: v.nullable(
    v.picklist(["waived", "moi_accepted", "conditional_admission_pathway"]),
  ),
});

const CategoryCResultSchema = v.object({
  applies: v.boolean(),
  missing_budget: v.boolean(),
  missing_country: v.boolean(),
  provided_budget_annual_gbp: v.nullable(v.number()),
  provided_countries: v.array(v.string()),
  budget_brackets: v.array(v.picklist(["high", "moderate", "low_no_tuition"])),
});

const CategoryDResultSchema = v.object({
  applies: v.boolean(),
  negative_filter_countries: v.array(v.string()),
});

export const WidgetSubmissionResponseSchema = v.object({
  status: v.picklist(["incomplete", "classified"]),
  problems: v.array(v.string()),
  assigned_categories: v.array(CategoryLetterSchema),
  category_a: v.nullable(CategoryAResultSchema),
  category_b: v.nullable(CategoryBResultSchema),
  category_c: v.nullable(CategoryCResultSchema),
  category_d: v.nullable(CategoryDResultSchema),
  // Admin lead-visibility Phase 1 (2026-07-31): the real submission_id
  // the backend generated and fired a fire-and-forget persistence write
  // for -- thread this onto the matching-search payload's own
  // submission_id (see StudentProfilePayload) so that call's real AI
  // response can be linked to the same real row.
  submission_id: v.nullable(v.string()),
});
export type WidgetSubmissionResponse = v.InferOutput<typeof WidgetSubmissionResponseSchema>;

// ── matching engine (Sprint 7 backend, widget-wired here) ──────────────

export const RankedCandidateSchema = v.object({
  alumni_id: v.nullable(v.string()),
  master_university_id: v.string(),
  university_name: v.string(),
  apply_url: v.nullable(v.string()),
  scholarship_available: v.nullable(v.boolean()),
  // Part A (2026-07-31): whether this candidate genuinely cleared the real
  // match threshold, vs. being a best-available fill so the response
  // always reaches its target count (3 alumni-path / 5 fallback-path).
  // Real investigation: for every realistic profile tested against the
  // live 242-university dataset, ZERO universities cleared the real
  // threshold -- false is the PRIMARY real-world case, not a rare one.
  meets_threshold: v.boolean(),
  // 3rd matching tier (2026-08-02, real bug fix): which tier produced THIS
  // specific candidate -- alumni_id alone can no longer distinguish a real
  // approved-corpus candidate from a real plain-fallback one (both have
  // alumni_id=null) now that a single response can mix all three tiers.
  source: v.picklist(["alumni", "approved_corpus", "fallback"]),
  rank: v.number(),
  justification: v.string(),
});
export type RankedCandidate = v.InferOutput<typeof RankedCandidateSchema>;

export const MatchResultSchema = v.object({
  // approved_prior_suggestion (2026-08-02, 3rd matching tier, docs/roadmap.md
  // §9.15): a real, counsellor-approved precedent, one tier down from a
  // real alumni outcome. Renders identically to the other real-match paths
  // on the widget side -- no dedicated UI treatment needed, same as how
  // alumni_precedent/university_fallback already don't distinguish
  // themselves visually beyond ClassificationResult's plain per-candidate
  // display.
  path: v.picklist([
    "alumni_precedent",
    "approved_prior_suggestion",
    "university_fallback",
    "no_match",
  ]),
  ranked_candidates: v.array(RankedCandidateSchema),
  reasoning_error: v.nullable(v.string()),
  message: v.nullable(v.string()),
  // Response-structure split (2026-07-31): whole-response opening/closing,
  // written once by the same reasoning call that produced
  // ranked_candidates -- never per-candidate content. null when the
  // reasoning call itself failed (reasoning_error is set) or there's
  // nothing to say (empty no_match).
  opening_message: v.nullable(v.string()),
  closing_advice: v.nullable(v.string()),
  // Additive, no_match-only (2026-07-31): real, honest advice on the
  // closest real near-miss universities -- null whenever nothing genuinely
  // close exists, or the advice call itself failed. Never force-generated.
  improvement_advice: v.nullable(v.string()),
  // Complementary to Stage 1's own regex-based gibberish check (widget.py's
  // _looks_like_gibberish, roadmap.md §9.17): this is the reasoning call's
  // own judgment on subtler cases the regex can't reliably catch. null in
  // the normal case -- only set when the student's OWN input text (name/
  // major/course, never the university content) looks like nonsensical
  // keyboard-mash rather than real information. Never set for a weak-but-
  // real answer ("Third Class," MOI-only, a blank field).
  data_quality_note: v.nullable(v.string()),
  // Email-OTP unlock (Sprint 8/9.x): true means the fields above/below have
  // already been redacted SERVER-SIDE (real gate, not a cosmetic blur --
  // see otp.redact_for_lock on the backend) -- ranked_candidates is
  // truncated to just the #1 entry with justification/apply_url stripped,
  // closing_advice/improvement_advice/data_quality_note are null. default
  // value so an older cached/stored response_json without this field still
  // parses.
  locked: v.optional(v.boolean(), false),
  locked_candidate_count: v.optional(v.nullable(v.number())),
});
export type MatchResult = v.InferOutput<typeof MatchResultSchema>;

// ── document-upload flow (Phase 1 backend: submit-documents + the
// review-screen finalize step) ──────────────────────────────

// What the widget sends when a student picks "Upload your documents" --
// contact info, plus the preference/manual fields that are always just
// placeholders here (blank/default) since the review screen is where a
// student actually fills them in; see student_submissions.py's
// SubmitDocumentsMetadata docstring for why cgpa_scale/desired_degree_level
// live here at all despite being manual-only fields.
export type SubmitDocumentsMetadata = {
  name: string;
  email: string;
  phone: string;
  // Always false from the widget now (2026-08-01 consolidation) -- the
  // standalone opt-in checkbox that used to set this on the contact screen
  // is gone; the review screen's single mandatory priority toggle is the
  // one real "should a counsellor reach out" signal. Kept (not removed)
  // since it's still a real, distinct DB column this flow writes to.
  consent_to_contact: boolean;
  cgpa_scale: CgpaScale;
  desired_degree_level: string;
  desired_course?: string | null;
  budget_annual_gbp?: number | null;
  preferred_countries: string[];
  intake_preference?: string | null;
  scholarship_required?: boolean | null;
};

const FieldSourceInfoSchema = v.object({
  filenames: v.array(v.string()),
  conflicting: v.boolean(),
});
export type FieldSourceInfo = v.InferOutput<typeof FieldSourceInfoSchema>;

const ExtractedFieldsResponseSchema = v.object({
  previous_major: v.nullable(v.string()),
  previous_degree_level: v.nullable(v.string()),
  cgpa: v.nullable(v.number()),
  // a QUALITATIVE grade for the SAME degree cgpa describes -- independent
  // of it, not a fallback only used when cgpa is absent.
  grade_descriptor: v.nullable(v.string()),
  english_test: v.nullable(EnglishTestSchema),
  work_experience_years: v.nullable(v.number()),
  publications_count: v.nullable(v.number()),
  visa_rejection_history: v.array(v.string()),
  // approximate mapping from the extraction's "requirement waived" fact
  // onto this self-declaration concept -- see the backend's
  // ExtractedFieldsResponse docstring. null means no document stated it.
  previous_education_fully_english: v.nullable(v.boolean()),
  moi_accepted: v.nullable(v.boolean()),
  nationality: v.nullable(v.string()),
  current_residence_country: v.nullable(v.string()),
});
export type ExtractedFieldsResponse = v.InferOutput<typeof ExtractedFieldsResponseSchema>;

export const SubmitDocumentsResponseSchema = v.object({
  submission_id: v.string(),
  classification: WidgetSubmissionResponseSchema,
  extracted_fields: ExtractedFieldsResponseSchema,
  field_sources: v.record(v.string(), FieldSourceInfoSchema),
  document_errors: v.record(v.string(), v.string()),
});
export type SubmitDocumentsResponse = v.InferOutput<typeof SubmitDocumentsResponseSchema>;

// The review screen's finalized values -- document-derived fields the
// student may have corrected, plus every preference/manual field. No
// name/email/phone (fixed at upload time, not editable here).
export type ReviewSubmissionRequest = {
  previous_major: string;
  previous_degree_level: string;
  // optional: satisfied by grade_descriptor instead when a document (or
  // the student) has no numeric CGPA/GPA at all.
  cgpa: number | null;
  grade_descriptor?: string | null;
  cgpa_scale: CgpaScale;
  desired_degree_level: string;
  desired_course?: string | null;
  english_test?: EnglishTest | null;
  previous_education_fully_english: boolean;
  moi_accepted: boolean;
  work_experience?: WorkExperience | null;
  visa_rejection_history: string[];
  budget_annual_gbp?: number | null;
  preferred_countries: string[];
  intake_preference?: string | null;
  scholarship_required?: boolean | null;
  nationality?: string | null;
  current_residence_country?: string | null;
  priority: "high" | "low";
};

// The embedding page sets this (data-api-url on the mount element) since the
// widget ships as a CDN script with no build-time knowledge of where it'll
// be deployed -- see main.tsx.
let apiUrl = "http://localhost:8000";

export function configureApiUrl(url: string): void {
  apiUrl = url;
}

export async function submitProfile(
  payload: StudentProfilePayload,
): Promise<WidgetSubmissionResponse> {
  const response = await fetch(`${apiUrl}/widget/submit-profile`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await response.text();
  if (!response.ok) {
    throw new Error(`submit-profile failed (${response.status}): ${body}`);
  }
  return v.parse(WidgetSubmissionResponseSchema, JSON.parse(body));
}

// Stage 2: called right after submitProfile/reviewSubmission returns
// status="classified" -- same StudentProfilePayload shape both already
// build, new endpoint. A failure here is caught by the caller and shown as
// a plain "couldn't fetch matches" note, never sent to the hard error
// screen -- the student already earned the Stage 1 result.
export async function searchMatches(payload: StudentProfilePayload): Promise<MatchResult> {
  const response = await fetch(`${apiUrl}/matching/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await response.text();
  if (!response.ok) {
    throw new Error(`matching search failed (${response.status}): ${body}`);
  }
  return v.parse(MatchResultSchema, JSON.parse(body));
}

const SEARCH_MATCHES_RETRY_DELAY_MS = 1500;

// 2026-07-31: a real "Failed to fetch" was seen twice in manual testing but
// never reproduced under automated re-verification -- real root cause
// unconfirmed (transient, per the investigation), so this adds resilience
// instead of chasing it further before the demo. One silent automatic
// retry after a short delay; if that ALSO fails, the error propagates to
// the caller as before, which shows a manual "Try again" button (see
// MatchResults.tsx) rather than a dead end.
export async function searchMatchesWithRetry(payload: StudentProfilePayload): Promise<MatchResult> {
  try {
    return await searchMatches(payload);
  } catch (exc) {
    console.error("matching search failed, retrying once:", exc);
    await new Promise((resolve) => setTimeout(resolve, SEARCH_MATCHES_RETRY_DELAY_MS));
    return await searchMatches(payload);
  }
}

// 2026-07-31: real-timed via curl against the live backend with a realistic
// PDF -- the real redact -> extract -> merge pipeline (up to 3 sequential
// real LLM calls) took 2m48s end to end. No client-side timeout existed
// before this (confirmed: fetch() had no AbortController at all), so
// whatever implicit timeout the browser/OS was applying around the
// ~2-minute mark was the real cause of "Failed to fetch" here, not a CORS
// or backend problem -- the backend was very likely still working (and
// succeeding) after the browser had already given up. Set generously above
// the real observed worst case, not tuned to the exact number.
const SUBMIT_DOCUMENTS_TIMEOUT_MS = 5 * 60 * 1000;

export async function submitDocuments(
  files: File[],
  metadata: SubmitDocumentsMetadata,
): Promise<SubmitDocumentsResponse> {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  form.append("metadata", JSON.stringify(metadata));

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), SUBMIT_DOCUMENTS_TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(`${apiUrl}/widget/submit-documents`, {
      method: "POST",
      body: form,
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timeoutId);
  }
  const body = await response.text();
  if (!response.ok) {
    // 429 (pre-deploy rate-limit fix): UploadFlow.tsx renders exc.message
    // directly to the student on this path (unlike MatchResults.tsx's
    // fixed generic copy for a /matching/search failure) -- surface the
    // backend's own friendly detail text plainly instead of wrapping it in
    // "submit-documents failed (429): {...}".
    if (response.status === 429) {
      const detail = JSON.parse(body).detail as string | undefined;
      throw new Error(detail ?? "Too many requests. Please wait a few minutes and try again.");
    }
    throw new Error(`submit-documents failed (${response.status}): ${body}`);
  }
  return v.parse(SubmitDocumentsResponseSchema, JSON.parse(body));
}

export async function reviewSubmission(
  submissionId: string,
  payload: ReviewSubmissionRequest,
): Promise<WidgetSubmissionResponse> {
  const response = await fetch(`${apiUrl}/widget/submissions/${submissionId}/review`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await response.text();
  if (!response.ok) {
    throw new Error(`review failed (${response.status}): ${body}`);
  }
  return v.parse(WidgetSubmissionResponseSchema, JSON.parse(body));
}

// ── email-OTP unlock (Sprint 8/9.x) ────────────────────────────────────

// Distinct from a plain Error -- verify-otp's 422 body carries a small
// structured shape ({code: "wrong"|"expired", attempts_remaining?}), not
// just a message string; MatchResults' verify form needs `code` to pick the
// right inline copy and `attemptsRemaining` to show the budget (only once
// the backend itself decides to surface it -- see otp.py's own docstring
// for why that's withheld until 2+ wrong tries).
export class OtpVerifyError extends Error {
  code: "wrong" | "expired";
  attemptsRemaining: number | null;
  constructor(code: "wrong" | "expired", attemptsRemaining: number | null) {
    super(`otp verify failed: ${code}`);
    this.code = code;
    this.attemptsRemaining = attemptsRemaining;
  }
}

export async function verifyOtp(submissionId: string, code: string): Promise<MatchResult> {
  const response = await fetch(`${apiUrl}/widget/submissions/${submissionId}/verify-otp`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  const body = await response.text();
  if (!response.ok) {
    if (response.status === 422) {
      const detail = JSON.parse(body).detail as
        | { code: "wrong"; attempts_remaining: number | null }
        | { code: "expired" };
      throw new OtpVerifyError(
        detail.code,
        detail.code === "wrong" ? detail.attempts_remaining : null,
      );
    }
    throw new Error(`verify-otp failed (${response.status}): ${body}`);
  }
  return v.parse(MatchResultSchema, JSON.parse(body));
}

const ResendOtpResponseSchema = v.object({ sent: v.boolean(), detail: v.string() });
export type ResendOtpResponse = v.InferOutput<typeof ResendOtpResponseSchema>;

export async function resendOtp(submissionId: string): Promise<ResendOtpResponse> {
  const response = await fetch(`${apiUrl}/widget/submissions/${submissionId}/resend-otp`, {
    method: "POST",
  });
  const body = await response.text();
  if (!response.ok) {
    throw new Error(`resend-otp failed (${response.status}): ${body}`);
  }
  return v.parse(ResendOtpResponseSchema, JSON.parse(body));
}

export async function changeContactEmail(
  submissionId: string,
  email: string,
): Promise<ResendOtpResponse> {
  const response = await fetch(`${apiUrl}/widget/submissions/${submissionId}/contact-email`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  const body = await response.text();
  if (!response.ok) {
    throw new Error(`contact-email change failed (${response.status}): ${body}`);
  }
  return v.parse(ResendOtpResponseSchema, JSON.parse(body));
}
