import { z } from "zod";

export const EnglishTestSchema = z.object({
  test_type: z.enum(["ielts", "pte", "toefl", "other"]),
  score: z.number().positive(),
});
export type EnglishTest = z.infer<typeof EnglishTestSchema>;

export const WorkExperienceSchema = z.object({
  years: z.number().min(0),
  field: z.string().nullable().optional(),
  publications_count: z.number().min(0),
});
export type WorkExperience = z.infer<typeof WorkExperienceSchema>;

export const CGPA_SCALES = [4, 5, 10, 100] as const;
export type CgpaScale = (typeof CGPA_SCALES)[number];

export type StudentProfilePayload = {
  name: string;
  email: string;
  phone: string;
  previous_major: string;
  previous_degree_level: string;
  cgpa: number;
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
};

const CategoryLetterSchema = z.enum(["A", "B", "C", "D"]);

const CategoryAResultSchema = z.object({ applies: z.boolean() });

const CategoryBResultSchema = z.object({
  applies: z.boolean(),
  resolution: z.enum(["waived", "moi_accepted", "conditional_admission_pathway"]).nullable(),
});

const CategoryCResultSchema = z.object({
  applies: z.boolean(),
  missing_budget: z.boolean(),
  missing_country: z.boolean(),
  provided_budget_annual_gbp: z.number().nullable(),
  provided_countries: z.array(z.string()),
  budget_brackets: z.array(z.enum(["high", "moderate", "low_no_tuition"])),
});

const CategoryDResultSchema = z.object({
  applies: z.boolean(),
  negative_filter_countries: z.array(z.string()),
});

export const WidgetSubmissionResponseSchema = z.object({
  status: z.enum(["incomplete", "classified"]),
  problems: z.array(z.string()),
  assigned_categories: z.array(CategoryLetterSchema),
  category_a: CategoryAResultSchema.nullable(),
  category_b: CategoryBResultSchema.nullable(),
  category_c: CategoryCResultSchema.nullable(),
  category_d: CategoryDResultSchema.nullable(),
});
export type WidgetSubmissionResponse = z.infer<typeof WidgetSubmissionResponseSchema>;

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
  return WidgetSubmissionResponseSchema.parse(JSON.parse(body));
}
