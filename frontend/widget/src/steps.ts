import type { CgpaScale, StudentProfilePayload } from "./api";
import { CGPA_SCALES } from "./api";

// Working draft accumulated as the student answers each step. hasEnglishTest
// only drives branching -- it never appears in the submitted payload.
export type Answers = Partial<StudentProfilePayload> & {
  hasEnglishTest?: boolean;
};

export type StepId =
  | "previous_major"
  | "previous_degree_level"
  | "cgpa_scale"
  | "cgpa"
  | "desired_degree_level"
  | "desired_course"
  | "preferred_countries"
  | "budget_annual_gbp"
  | "intake_preference"
  | "has_english_test"
  | "english_test_type"
  | "english_test_score"
  | "previous_education_fully_english"
  | "moi_accepted"
  | "work_experience_years"
  | "work_experience_field"
  | "work_experience_publications"
  | "visa_rejection_history";

type TextStep = {
  kind: "text";
  prompt: string;
  optional?: boolean;
  commit: (value: string, answers: Answers) => Answers;
};

type NumberStep = {
  kind: "number";
  prompt: string;
  optional?: boolean;
  min?: number;
  max?: number;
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

export type Step = TextStep | NumberStep | YesNoStep | SelectStep | TagsStep;

export const STEPS: Record<StepId, Step> = {
  previous_major: {
    kind: "text",
    prompt: "What was your previous major or field of study?",
    commit: (value, a) => ({ ...a, previous_major: value }),
  },
  previous_degree_level: {
    kind: "text",
    prompt: "What degree level was that (e.g. BSc, Diploma, MSc)?",
    commit: (value, a) => ({ ...a, previous_degree_level: value }),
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
  desired_degree_level: {
    kind: "text",
    prompt: "What degree level are you hoping to study next (e.g. Masters, PhD)?",
    commit: (value, a) => ({ ...a, desired_degree_level: value }),
  },
  desired_course: {
    kind: "text",
    prompt: "Any specific course or program in mind? (optional)",
    optional: true,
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
  intake_preference: {
    kind: "text",
    prompt: "Any preferred intake (e.g. September 2026)? (optional)",
    optional: true,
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
    min: 0,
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
  visa_rejection_history: {
    kind: "tags",
    prompt: "Have you ever had a visa application rejected? If so, which countries? (optional)",
    optional: true,
    commit: (value, a) => ({ ...a, visa_rejection_history: value }),
  },
};

export const FIRST_STEP: StepId = "previous_major";

// Tokens that mean "none" when present as a WHOLE WORD anywhere in the
// response ("no rejection", "not rejected", "never rejected", "haven't had
// any"). Checked as whole tokens, never substrings -- a plain
// input.includes("no") would misfire on a real country name like "Norway"
// or "Mongolia", which this field (visa_rejection_history/
// preferred_countries) legitimately expects as answers.
const NEGATION_TOKENS = new Set([
  "no",
  "none",
  "not",
  "never",
  "nope",
  "nil",
  "nada",
  "nothing",
  "n/a",
  "na",
  "haven't",
  "hasn't",
  "hadn't",
]);

// Checked on the WHOLE input before comma-splitting -- otherwise "no" (or
// "no rejection") ends up stored as a literal tag value.
export function isNegativeTagResponse(input: string): boolean {
  const normalized = input.trim().toLowerCase();
  if (!normalized) return false;
  const tokens = normalized.split(/[^a-z0-9'/]+/).filter(Boolean);
  return tokens.some((token) => NEGATION_TOKENS.has(token));
}

export function nextStepId(current: StepId, answers: Answers): StepId | "submit" {
  switch (current) {
    case "previous_major":
      return "previous_degree_level";
    case "previous_degree_level":
      return "cgpa_scale";
    case "cgpa_scale":
      return "cgpa";
    case "cgpa":
      return "desired_degree_level";
    case "desired_degree_level":
      return "desired_course";
    case "desired_course":
      return "preferred_countries";
    case "preferred_countries":
      return "budget_annual_gbp";
    case "budget_annual_gbp":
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
        : "visa_rejection_history";
    case "work_experience_field":
      return "work_experience_publications";
    case "work_experience_publications":
      return "visa_rejection_history";
    case "visa_rejection_history":
      return "submit";
  }
}

// HTML <input type="number"> defaults its step to 1 when unset, silently
// rejecting decimals (e.g. 3.97, 5.6) with a native "nearest valid values"
// error. cgpa needs real decimal precision; english_test_score needs IELTS's
// well-known 0.5 banding specifically -- everything else is left maximally
// permissive rather than guessing at a domain-specific increment.
export function getNumberStepAttr(id: StepId, answers: Answers): number | "any" {
  if (id === "cgpa") return 0.01;
  if (id === "english_test_score" && answers.english_test?.test_type === "ielts") return 0.5;
  return "any";
}

export function buildPayload(answers: Answers): StudentProfilePayload {
  return {
    previous_major: answers.previous_major ?? "",
    previous_degree_level: answers.previous_degree_level ?? "",
    cgpa: answers.cgpa ?? 0,
    cgpa_scale: answers.cgpa_scale ?? 4,
    desired_degree_level: answers.desired_degree_level ?? "",
    desired_course: answers.desired_course ?? null,
    preferred_countries: answers.preferred_countries ?? [],
    budget_annual_gbp: answers.budget_annual_gbp ?? null,
    intake_preference: answers.intake_preference ?? null,
    english_test: answers.english_test ?? null,
    previous_education_fully_english: answers.previous_education_fully_english ?? false,
    moi_accepted: answers.moi_accepted ?? false,
    visa_rejection_history: answers.visa_rejection_history ?? [],
    work_experience: answers.work_experience ?? null,
  };
}
