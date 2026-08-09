import { type CgpaScale, type ExtractedFieldsResponse } from "./api";

export type ReviewForm = {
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

export function initialReviewForm(extracted: ExtractedFieldsResponse): ReviewForm {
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
