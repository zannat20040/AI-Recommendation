import type { CgpaScale, StudentProfilePayload } from "./api";
import { CGPA_SCALES } from "./api";

// Working draft accumulated as the student answers each step. hasEnglishTest/
// hasNumericGrade only drive branching -- they never appear in the submitted
// payload.
export type Answers = Partial<StudentProfilePayload> & {
  hasEnglishTest?: boolean;
  hasNumericGrade?: boolean;
};

export type StepId =
  | "name"
  | "previous_major"
  | "previous_degree_level"
  | "has_numeric_grade"
  | "cgpa_scale"
  | "cgpa"
  | "grade_descriptor"
  | "desired_degree_level"
  | "desired_course"
  | "preferred_countries"
  | "budget_annual_gbp"
  | "scholarship_required"
  | "intake_preference"
  | "has_english_test"
  | "english_test_type"
  | "english_test_score"
  | "previous_education_fully_english"
  | "moi_accepted"
  | "work_experience_years"
  | "work_experience_field"
  | "work_experience_publications"
  | "nationality"
  | "current_residence_country"
  | "visa_rejection_history"
  | "contact_info"
  | "counsellor_contact";

type TextStep = {
  kind: "text";
  prompt: string;
  optional?: boolean;
  maxLength: number;
  // intake_preference only: a bare year like "2026" is a legitimate, if
  // incomplete, answer -- not garbage -- so it's exempt from the
  // must-contain-a-letter rule every other free-text field gets.
  skipLetterCheck?: boolean;
  // nationality/current_residence_country only: validated as a single real
  // country (validateSingleCountry) instead of the generic letter-check --
  // same boolean-flag pattern as skipLetterCheck, not a new step kind.
  validateCountry?: boolean;
  commit: (value: string, answers: Answers) => Answers;
};

// A plain number for a fixed bound (e.g. cgpa's min: 0), or a function when
// the bound depends on an earlier answer (e.g. english_test_score's range
// depends on which test_type was picked in the previous step) -- see
// resolveNumberBound below.
type NumberBound = number | ((answers: Answers) => number | undefined);

type NumberStep = {
  kind: "number";
  prompt: string;
  optional?: boolean;
  min?: NumberBound;
  max?: NumberBound;
  commit: (value: number, answers: Answers) => Answers;
  // Only needed when "skipped" isn't equivalent to "answered 0" -- e.g. a
  // budget of 0 is a real (if unusual) value, not "not specified". Falls
  // back to commit(0, answers) when omitted.
  skip?: (answers: Answers) => Answers;
};

type YesNoStep = {
  kind: "yesno";
  prompt: string;
  commit: (value: boolean, answers: Answers) => Answers;
};

type SelectStep = {
  kind: "select";
  prompt: string;
  options: { label: string; value: string }[];
  commit: (value: string, answers: Answers) => Answers;
};

type TagsStep = {
  kind: "tags";
  prompt: string;
  optional: true;
  commit: (value: string[], answers: Answers) => Answers;
};

// Asks for email + phone TOGETHER as one conversational question, answered
// as one action -- not two sequential steps -- since they're collected for
// the same reason (delivering results) and framed as a single ask.
type ContactStep = {
  kind: "contact";
  prompt: string;
  commit: (email: string, phone: string, answers: Answers) => Answers;
};

export type Step = TextStep | NumberStep | YesNoStep | SelectStep | TagsStep | ContactStep;

// Resolves a NumberStep's min/max, which may depend on an earlier answer
// (e.g. english_test_score's valid range depends on the test_type picked in
// the previous step) rather than being a fixed bound.
export function resolveNumberBound(bound: NumberBound | undefined, answers: Answers): number | undefined {
  return typeof bound === "function" ? bound(answers) : bound;
}

// Each test_type has its own real scale -- never interchangeable. Mirrors
// app/services/widget.py's EnglishTestSchema validator exactly: IELTS bands
// 0-9 in 0.5 increments, PTE Academic 10-90 in whole points, TOEFL (iBT)
// 0-120. "other" has no defined scale, so it's just a generous sanity
// ceiling against obvious garbage, not a real range. Exported so
// UploadFlow.tsx's review screen can enforce the identical ranges instead
// of re-deciding them.
export const ENGLISH_TEST_SCORE_RANGES: Record<string, { min: number; max: number }> = {
  ielts: { min: 0, max: 9 },
  pte: { min: 10, max: 90 },
  toefl: { min: 0, max: 120 },
  other: { min: 0, max: 999 },
};

function _englishTestScoreRange(answers: Answers): { min: number; max: number } {
  const testType = answers.english_test?.test_type ?? "ielts";
  return ENGLISH_TEST_SCORE_RANGES[testType] ?? ENGLISH_TEST_SCORE_RANGES.ielts;
}

export const STEPS: Record<StepId, Step> = {
  name: {
    kind: "text",
    prompt: "Hi! What's your name?",
    maxLength: 255,
    commit: (value, a) => ({ ...a, name: value }),
  },
  previous_major: {
    kind: "text",
    prompt: "What was your previous major or field of study?",
    maxLength: 255,
    commit: (value, a) => ({ ...a, previous_major: value }),
  },
  previous_degree_level: {
    kind: "text",
    prompt: "What degree level was that (e.g. BSc, Diploma, MSc)?",
    maxLength: 100,
    commit: (value, a) => ({ ...a, previous_degree_level: value }),
  },
  has_numeric_grade: {
    kind: "yesno",
    prompt: "Do you have a numeric CGPA/GPA?",
    commit: (value, a) => ({ ...a, hasNumericGrade: value }),
  },
  cgpa_scale: {
    kind: "select",
    prompt: "What scale is your CGPA/GPA on?",
    options: CGPA_SCALES.map((scale) => ({ label: `Out of ${scale}`, value: String(scale) })),
    commit: (value, a) => ({ ...a, cgpa_scale: Number(value) as CgpaScale }),
  },
  cgpa: {
    kind: "number",
    prompt: "What was your CGPA/GPA?",
    min: 0,
    commit: (value, a) => ({ ...a, cgpa: value }),
  },
  // Reached ONLY when has_numeric_grade was answered "No" (see nextStepId
  // below) -- at that point there is no numeric CGPA to fall back on, and
  // the backend's check_minimum_threshold() requires cgpa OR grade_descriptor,
  // so this step is deliberately NOT optional (no Skip button renders, per
  // ChatFlow.tsx's `step.optional &&` guard) unlike most other free-text
  // steps here.
  grade_descriptor: {
    kind: "text",
    prompt: "What grade or class did you receive instead (e.g. First Class Honours, Distinction)?",
    maxLength: 255,
    commit: (value, a) => ({ ...a, grade_descriptor: value || null }),
  },
  desired_degree_level: {
    kind: "text",
    prompt: "What degree level are you hoping to study next (e.g. Masters, PhD)?",
    maxLength: 100,
    commit: (value, a) => ({ ...a, desired_degree_level: value }),
  },
  desired_course: {
    kind: "text",
    prompt: "Any specific course or program in mind? (optional)",
    optional: true,
    maxLength: 255,
    commit: (value, a) => ({ ...a, desired_course: value || null }),
  },
  preferred_countries: {
    kind: "tags",
    prompt: "Which countries would you like to study in? (comma-separated, optional)",
    optional: true,
    commit: (value, a) => ({ ...a, preferred_countries: value }),
  },
  budget_annual_gbp: {
    kind: "number",
    prompt: "What's your annual budget in GBP? (optional -- leave blank or tap Skip if you don't have one)",
    optional: true,
    min: 0,
    commit: (value, a) => ({ ...a, budget_annual_gbp: value }),
    skip: (a) => ({ ...a, budget_annual_gbp: null }),
  },
  scholarship_required: {
    kind: "yesno",
    prompt: "Would you need a scholarship to help fund your studies?",
    commit: (value, a) => ({ ...a, scholarship_required: value }),
  },
  intake_preference: {
    kind: "text",
    prompt: "Any preferred intake (e.g. September 2026)? (optional)",
    optional: true,
    maxLength: 50,
    skipLetterCheck: true, // a bare year like "2026" is a legitimate answer here
    commit: (value, a) => ({ ...a, intake_preference: value || null }),
  },
  has_english_test: {
    kind: "yesno",
    prompt: "Do you have an English proficiency test score (IELTS, PTE, TOEFL)?",
    commit: (value, a) => ({ ...a, hasEnglishTest: value }),
  },
  english_test_type: {
    kind: "select",
    prompt: "Which test did you take?",
    options: [
      { label: "IELTS", value: "ielts" },
      { label: "PTE", value: "pte" },
      { label: "TOEFL", value: "toefl" },
      { label: "Other", value: "other" },
    ],
    commit: (value, a) => ({
      ...a,
      english_test: { test_type: value as "ielts" | "pte" | "toefl" | "other", score: 0 },
    }),
  },
  english_test_score: {
    kind: "number",
    prompt: "What score did you get?",
    min: (a) => _englishTestScoreRange(a).min,
    max: (a) => _englishTestScoreRange(a).max,
    commit: (value, a) => ({
      ...a,
      english_test: a.english_test ? { ...a.english_test, score: value } : undefined,
    }),
  },
  previous_education_fully_english: {
    kind: "yesno",
    prompt: "Was your previous degree taught entirely in English?",
    commit: (value, a) => ({ ...a, previous_education_fully_english: value }),
  },
  moi_accepted: {
    kind: "yesno",
    prompt: "Do you have an accepted Medium of Instruction (MOI) letter?",
    commit: (value, a) => ({ ...a, moi_accepted: value }),
  },
  work_experience_years: {
    kind: "number",
    prompt: "Years of work experience, if any? (optional, enter 0 to skip)",
    optional: true,
    min: 0,
    commit: (value, a) => ({
      ...a,
      work_experience: value > 0 ? { years: value, publications_count: 0 } : null,
    }),
  },
  work_experience_field: {
    kind: "text",
    prompt: "What field was that work experience in? (optional)",
    optional: true,
    maxLength: 100,
    commit: (value, a) => ({
      ...a,
      work_experience: a.work_experience ? { ...a.work_experience, field: value || null } : a.work_experience,
    }),
  },
  work_experience_publications: {
    kind: "number",
    prompt: "How many publications, if any? (optional, enter 0 to skip)",
    optional: true,
    min: 0,
    commit: (value, a) => ({
      ...a,
      work_experience: a.work_experience
        ? { ...a.work_experience, publications_count: value }
        : a.work_experience,
    }),
  },
  nationality: {
    kind: "text",
    // Phrased to elicit a country name ("Bangladesh"), not a demonym
    // adjective ("Bangladeshi") -- validateCountry checks against real
    // ISO country names (i18n-iso-countries), which don't recognize
    // demonyms at all (verified: getAlpha2Code("Bangladeshi") ->
    // undefined, getAlpha2Code("British") -> undefined). Asking "your
    // nationality?" is the more natural phrasing but would reject the
    // single most common real answer shape -- this is a copy fix, not a
    // validation-logic change.
    prompt: "What's your country of nationality? (optional)",
    optional: true,
    maxLength: 100, // matches alumni_nationality's VARCHAR(100)
    validateCountry: true,
    commit: (value, a) => ({ ...a, nationality: value || null }),
  },
  current_residence_country: {
    kind: "text",
    prompt: "Which country do you currently live in? (optional)",
    optional: true,
    maxLength: 100,
    validateCountry: true,
    commit: (value, a) => ({ ...a, current_residence_country: value || null }),
  },
  visa_rejection_history: {
    kind: "tags",
    prompt: "Have you ever had a visa application rejected? If so, which countries? (optional)",
    optional: true,
    commit: (value, a) => ({ ...a, visa_rejection_history: value }),
  },
  contact_info: {
    kind: "contact",
    prompt:
      "Great, we've got everything we need! To send you your personalized university " +
      "matches, what's the best email and phone number to reach you at?",
    commit: (email, phone, a) => ({ ...a, email, phone }),
  },
  // Mandatory (no Skip button ever renders for a yesno step -- see
  // ChatFlow.tsx's showSkip guard), unlike consent_to_contact on the
  // upload flow's contact screen, which is a distinct, optional concept.
  // Drives the admin /leads page's triage priority, never read by
  // classify_profile()/check_minimum_threshold()/evaluate_category_matrix.
  counsellor_contact: {
    kind: "yesno",
    prompt: "Would you like a counsellor to reach out to you directly?",
    commit: (value, a) => ({ ...a, priority: value ? "high" : "low" }),
  },
};

export const FIRST_STEP: StepId = "name";

export function nextStepId(current: StepId, answers: Answers): StepId | "submit" {
  switch (current) {
    case "name":
      return "previous_major";
    case "previous_major":
      return "previous_degree_level";
    case "previous_degree_level":
      return "has_numeric_grade";
    case "has_numeric_grade":
      return answers.hasNumericGrade ? "cgpa_scale" : "grade_descriptor";
    case "cgpa_scale":
      return "cgpa";
    case "cgpa":
      return "desired_degree_level";
    case "grade_descriptor":
      return "desired_degree_level";
    case "desired_degree_level":
      return "desired_course";
    case "desired_course":
      return "preferred_countries";
    case "preferred_countries":
      return "budget_annual_gbp";
    case "budget_annual_gbp":
      return "scholarship_required";
    case "scholarship_required":
      return "intake_preference";
    case "intake_preference":
      return "has_english_test";
    case "has_english_test":
      return answers.hasEnglishTest ? "english_test_type" : "previous_education_fully_english";
    case "english_test_type":
      return "english_test_score";
    case "english_test_score":
      return "work_experience_years";
    case "previous_education_fully_english":
      return answers.previous_education_fully_english ? "work_experience_years" : "moi_accepted";
    case "moi_accepted":
      return "work_experience_years";
    case "work_experience_years":
      return (answers.work_experience?.years ?? 0) > 0
        ? "work_experience_field"
        : "nationality";
    case "work_experience_field":
      return "work_experience_publications";
    case "work_experience_publications":
      return "nationality";
    case "nationality":
      return "current_residence_country";
    case "current_residence_country":
      return "visa_rejection_history";
    case "visa_rejection_history":
      return "contact_info";
    case "contact_info":
      return "counsellor_contact";
    case "counsellor_contact":
      return "submit";
  }
}

// HTML <input type="number"> defaults its step to 1 when unset, silently
// rejecting decimals (e.g. 3.97, 5.6) with a native "nearest valid values"
// error. cgpa needs real decimal precision; english_test_score needs IELTS's
// well-known 0.5 banding specifically -- everything else is left maximally
// permissive rather than guessing at a domain-specific increment. Exported
// so the document-upload review screen's inputs (UploadFlow.tsx) can reuse
// the exact same increments instead of re-deciding them.
export const CGPA_STEP = 0.01;
export const IELTS_SCORE_STEP = 0.5;

export function getNumberStepAttr(id: StepId, answers: Answers): number | "any" {
  if (id === "cgpa") return CGPA_STEP;
  if (id === "english_test_score" && answers.english_test?.test_type === "ielts")
    return IELTS_SCORE_STEP;
  return "any";
}

export function buildPayload(answers: Answers): StudentProfilePayload {
  return {
    name: answers.name ?? "",
    email: answers.email ?? "",
    phone: answers.phone ?? "",
    previous_major: answers.previous_major ?? "",
    previous_degree_level: answers.previous_degree_level ?? "",
    // no "?? 0" fallback -- a genuinely-missing cgpa (the "no" branch of
    // has_numeric_grade) must reach the backend as null, not a fabricated
    // 0.0, which check_minimum_threshold() would otherwise treat as a
    // real (if terrible) CGPA rather than "not provided".
    cgpa: answers.cgpa ?? null,
    grade_descriptor: answers.grade_descriptor ?? null,
    cgpa_scale: answers.cgpa_scale ?? 4,
    desired_degree_level: answers.desired_degree_level ?? "",
    desired_course: answers.desired_course ?? null,
    preferred_countries: answers.preferred_countries ?? [],
    budget_annual_gbp: answers.budget_annual_gbp ?? null,
    scholarship_required: answers.scholarship_required ?? null,
    intake_preference: answers.intake_preference ?? null,
    english_test: answers.english_test ?? null,
    previous_education_fully_english: answers.previous_education_fully_english ?? false,
    moi_accepted: answers.moi_accepted ?? false,
    visa_rejection_history: answers.visa_rejection_history ?? [],
    work_experience: answers.work_experience ?? null,
    nationality: answers.nationality ?? null,
    current_residence_country: answers.current_residence_country ?? null,
    // mandatory yesno step (counsellor_contact) always sets this before
    // submit is reachable -- "low" fallback only matters if buildPayload is
    // ever called before that step runs (never true in the real flow).
    priority: answers.priority ?? "low",
  };
}
