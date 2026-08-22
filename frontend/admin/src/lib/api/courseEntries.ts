import { z } from "zod";
import { ApiError } from "./client";
import { request } from "./client";

export const CourseDetailsSchema = z.object({
  course_name: z.string().trim().min(1, "Course name is required").max(255),
  degree_level: z.string().trim().min(1, "Degree level is required").max(100),
  duration: z.string().trim().min(1, "Duration is required").max(255),
  intakes: z.array(z.string().trim().min(1)).min(1, "At least one intake is required"),
  study_mode: z.string().trim().min(1, "Study mode is required").max(100),
  campus: z.string().trim().min(1, "Campus is required").max(255),
  // Not required (unlike the other CourseDetails fields) -- two real
  // course entries already existed before this field was added, with no
  // value for it at all; requiring it here would block editing them
  // until someone backfills a value neither the reference format nor
  // this schema actually demands.
  programme_period: z.string().trim().max(255),
});

export const EntryRequirementsSchema = z.object({
  academic: z.string().trim().min(1, "Academic requirement is required").max(1000),
  english_test_type: z.string().max(20).nullable(),
  english_min_score: z.number().nullable(),
  english_notes: z.string().max(500).nullable(),
  country_specific_requirements: z.string().max(2000).nullable(),
  required_documents: z.array(z.string()),
  additional_requirements: z.string().max(2000).nullable(),
});

export const FeesSchema = z.object({
  tuition_annual_gbp: z.number().int().min(0, "Tuition fee can't be negative"),
  deposit_amount_gbp: z.number().int().min(0, "Deposit amount can't be negative").nullable(),
  deposit_notes: z.string().max(500).nullable(),
});

export const ScholarshipSchema = z.object({
  name: z.string().trim().min(1, "Scholarship name is required").max(255),
  eligibility: z.string().trim().min(1, "Eligibility is required").max(2000),
  amount: z.string().trim().min(1, "Amount is required").max(255),
  deadline: z.string().nullable(), // ISO date (YYYY-MM-DD) or null
});

export const AccommodationSchema = z.object({
  university_accommodation: z.string().max(2000).nullable(),
  private_accommodation: z.string().max(2000).nullable(),
});

export const ImportantDatesSchema = z.object({
  application_deadline: z.string().nullable(),
  scholarship_deadline: z.string().nullable(),
  deposit_deadline: z.string().nullable(),
  cas_deadline: z.string().nullable(),
});

export const EnrolmentSchema = z.object({
  induction_date: z.string().nullable(),
  course_start_date: z.string().nullable(),
  latest_arrival_date: z.string().nullable(),
});

export const CourseEntryFieldsSchema = z.object({
  course_details: CourseDetailsSchema,
  entry_requirements: EntryRequirementsSchema,
  fees: FeesSchema,
  scholarships: z.array(ScholarshipSchema),
  accommodation: AccommodationSchema,
  important_dates: ImportantDatesSchema,
  enrolment: EnrolmentSchema,
});
export type CourseEntryFields = z.infer<typeof CourseEntryFieldsSchema>;

export const CourseEntrySchema = z.object({
  id: z.number(),
  master_university_id: z.string(),
  course_name: z.string(),
  degree_level: z.string(),
  fields: CourseEntryFieldsSchema,
  created_at: z.string(),
  updated_at: z.string(),
});
export type CourseEntry = z.infer<typeof CourseEntrySchema>;

// Minimal id+name pair for the standalone /course-entries picker page --
// deliberately not UniversitySummarySchema (gated on universities:read,
// carries chunk/pending-field counts a course-entries-only role shouldn't
// need or see).
export const UniversityOptionSchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  course_pdf_completed: z.boolean(),
  course_pdf_downloaded: z.boolean(),
  course_entry_count: z.number().int(),
});
export type UniversityOption = z.infer<typeof UniversityOptionSchema>;

// Shared, university-level tracking markers -- not per-user. Both are
// reset to false server-side whenever a course entry for that
// university is created/updated/deleted, so a stale status never
// survives changed course data.
export const CoursePdfStatusSchema = z.object({
  completed: z.boolean(),
  downloaded: z.boolean(),
});
export type CoursePdfStatus = z.infer<typeof CoursePdfStatusSchema>;

function parseFilenameFromContentDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const starMatch = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (starMatch) {
    try {
      return decodeURIComponent(starMatch[1]);
    } catch {
      // malformed percent-encoding -- fall through to the plain form below
    }
  }
  const plainMatch = header.match(/filename="([^"]*)"/i);
  return plainMatch ? plainMatch[1] : fallback;
}

// PDF/ZIP downloads aren't JSON, so they bypass request()'s schema-parse
// flow entirely -- same-origin proxy path, real filename recovered from
// Content-Disposition (the proxy route forwards it specifically for this).
async function downloadFile(
  path: string,
  fallbackFilename: string,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`/api/backend${path}`);
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    throw new ApiError(typeof detail === "string" ? detail : `${response.status} ${response.statusText}`);
  }
  const blob = await response.blob();
  const filename = parseFilenameFromContentDisposition(
    response.headers.get("content-disposition"),
    fallbackFilename,
  );
  return { blob, filename };
}

export const courseEntriesApi = {
  listUniversitiesForCourseEntries: () =>
    request(z.array(UniversityOptionSchema), `/course-entries`),
  listCourseEntries: (id: string) =>
    request(z.array(CourseEntrySchema), `/universities/${id}/course-entries`),
  createCourseEntry: (id: string, fields: CourseEntryFields) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries`, {
      method: "POST",
      body: JSON.stringify(fields),
    }),
  updateCourseEntry: (id: string, entryId: number, fields: CourseEntryFields) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries/${entryId}`, {
      method: "PUT",
      body: JSON.stringify(fields),
    }),
  // Real hard delete -- confirmed design, no chunk/Pinecone cascade exists
  // for this table, so (unlike removePdf/removeUrl) there's no Restore.
  deleteCourseEntry: (id: string, entryId: number) =>
    request(z.unknown(), `/universities/${id}/course-entries/${entryId}`, { method: "DELETE" }),
  downloadCoursePdf: (id: string, entryId: number) =>
    downloadFile(`/universities/${id}/course-entries/${entryId}/pdf`, "course.pdf"),
  downloadCoursesZip: (id: string) =>
    downloadFile(`/universities/${id}/course-entries/zip`, "courses.zip"),
  setCourseEntriesCompleted: (id: string, completed: boolean) =>
    request(CoursePdfStatusSchema, `/universities/${id}/course-entries/completed`, {
      method: "PATCH",
      body: JSON.stringify({ completed }),
    }),
  setCourseEntriesDownloaded: (id: string, downloaded: boolean) =>
    request(CoursePdfStatusSchema, `/universities/${id}/course-entries/downloaded`, {
      method: "PATCH",
      body: JSON.stringify({ downloaded }),
    }),
};
