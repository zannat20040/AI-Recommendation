import type { StudentProfilePayload } from "./api";
import type { Answers } from "./steps";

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
