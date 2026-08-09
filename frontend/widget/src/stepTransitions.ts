import type { Answers, StepId } from "./steps";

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
