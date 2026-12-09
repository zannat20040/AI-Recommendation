import { z } from "zod";
import { request } from "./client";

// Intake-based course catalog (docs/adr-intake-based-courses.md). Mirrors
// backend app/services/courses.py + refresh_engine.py + course_discovery.py.

const NullableText = z.string().nullable();
const NullableDate = z.string().nullable(); // ISO YYYY-MM-DD

export const IntakeScholarshipSchema = z.object({
  name: z.string(),
  amount: NullableText,
  eligibility: NullableText,
  deadline: NullableDate,
});

export const IntakeDataSchema = z.object({
  academic_requirement: NullableText,
  english_requirement: NullableText,
  country_specific_requirement: NullableText,
  required_documents: z.array(z.string()),
  additional_requirements: NullableText,
  fees: NullableText,
  scholarships: z.array(IntakeScholarshipSchema),
  no_scholarship: z.boolean(),
  university_accommodation: NullableText,
  private_accommodation: NullableText,
  key_dates: NullableText,
});
export type IntakeData = z.infer<typeof IntakeDataSchema>;

export const TextImportResultSchema = z.object({
  courses_created: z.number(),
  intakes_created: z.number(),
  intakes_updated: z.number(),
  pdfs_pushed: z.number(),
  scrape: z.string(),
  issues: z.array(z.string()),
  message: z.string().nullable(),
  facts_staged: z.array(z.string()),
  facts_error: z.string().nullable(),
});

export const RewriteResultSchema = z.object({
  data: IntakeDataSchema,
  rewritten: z.array(z.string()),
  kept_original: z.array(z.string()),
});
export type RewriteResult = z.infer<typeof RewriteResultSchema>;

export const EMPTY_INTAKE_DATA: IntakeData = {
  academic_requirement: null,
  english_requirement: null,
  country_specific_requirement: null,
  required_documents: [],
  additional_requirements: null,
  fees: null,
  scholarships: [],
  no_scholarship: false,
  university_accommodation: null,
  private_accommodation: null,
  key_dates: null,
};

export const CourseSchema = z.object({
  id: z.number(),
  master_university_id: z.string(),
  course_name: z.string(),
  degree_level: z.string(),
  campus: z.string(),
  study_mode: z.string(),
  duration: z.string(),
  ai_created: z.boolean(),
  needs_review: z.boolean(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Course = z.infer<typeof CourseSchema>;

export const CourseSummarySchema = CourseSchema.extend({
  intake_count: z.number(),
  active_intake_count: z.number(),
});
export type CourseSummary = z.infer<typeof CourseSummarySchema>;

export const CoursePageSchema = z.object({
  items: z.array(CourseSummarySchema),
  total: z.number(),
});

export const IntakeSchema = z.object({
  id: z.number(),
  course_id: z.number(),
  intake_month: z.number().nullable(),
  intake_term: z.string().nullable().optional(),
  intake_year: z.number(),
  status: z.enum(["active", "inactive"]),
  inactive_reason: NullableText,
  inactive_at: NullableText,
  data: IntakeDataSchema,
  field_provenance: z.record(z.unknown()),
  pushed_pdf_source_id: NullableText,
  pushed_at: NullableText,
  last_refreshed_at: NullableText,
  last_refresh_state: NullableText,
  last_refresh_error: NullableText,
  created_at: z.string(),
  updated_at: z.string(),
  label: z.string(),
  fill_percent: z.number(),
  needs_push: z.boolean(),
});
export type Intake = z.infer<typeof IntakeSchema>;

export const CourseDetailSchema = z.object({
  course: CourseSchema,
  intakes: z.array(IntakeSchema),
});

export const IntakeHistoryEntrySchema = z.object({
  id: z.number(),
  intake_id: z.number(),
  changed_at: z.string(),
  source: z.string(),
  actor: NullableText,
  diff: z.record(z.unknown()),
});

export const PushResultSchema = z.object({
  intake: IntakeSchema,
  pdf_id: z.string(),
  scrape: z.enum(["enqueued", "busy", "deferred"]),
  task_id: NullableText,
});

// ── discovery + runs ──

export const DiscoveredUrlSchema = z.object({
  id: z.number(),
  url: z.string(),
  category: z.string(),
  course_name_hint: NullableText,
  lastmod: NullableText,
  state: z.enum(["new", "accepted", "ignored", "gone"]),
  last_ingested_at: NullableText,
});
export type DiscoveredUrl = z.infer<typeof DiscoveredUrlSchema>;

export const DiscoveredUrlPageSchema = z.object({
  items: z.array(DiscoveredUrlSchema),
  total: z.number(),
  limit: z.number(),
  offset: z.number(),
});

export const DiscoveryStatusSchema = z.object({
  status: z.enum(["idle", "queued", "running", "done", "failed"]),
  error: z.string().optional(),
  error_class: z.string().optional(),
  report: z
    .object({
      candidates: z.number(),
      new: z.number(),
      changed: z.number(),
      gone: z.number(),
      sitemap_found: z.boolean(),
      truncated: z.boolean(),
    })
    .passthrough()
    .optional(),
});
export type DiscoveryStatus = z.infer<typeof DiscoveryStatusSchema>;

export const WorkerStatusSchema = z.object({
  jobs_in_line: z.number(),
  runs: z.array(
    z.object({
      run_id: z.number(),
      university_id: z.string(),
      university_name: z.string(),
      status: z.string(),
      mode: z.string(),
      minutes_since_activity: z.number(),
      working_now: z.boolean(),
    }),
  ),
  searches: z.array(z.object({ university_id: z.string(), status: z.string() })),
});
export type WorkerStatus = z.infer<typeof WorkerStatusSchema>;

export const RunSchema = z.object({
  id: z.number(),
  master_university_id: z.string(),
  status: z.enum([
    "queued",
    "running",
    "paused",
    "completed",
    "completed_with_errors",
    "cancelled",
  ]),
  pause_reason: NullableText,
  mode: z.enum(["refresh", "ingest"]),
  scope: z.record(z.unknown()),
  result: z.record(z.unknown()),
  created_by: NullableText,
  created_at: z.string(),
  started_at: NullableText,
  finished_at: NullableText,
  counts: z.record(z.number()),
});
export type Run = z.infer<typeof RunSchema>;

export const RunItemSchema = z.object({
  id: z.number(),
  run_id: z.number(),
  url: z.string(),
  position: z.number(),
  state: z.enum(["pending", "running", "done", "skipped", "needs_paste"]),
  error_class: NullableText,
  error_detail: NullableText,
  attempts: z.number(),
  result: z.record(z.unknown()),
});
export type RunItem = z.infer<typeof RunItemSchema>;

// ── form validation (Zod, strict, submit-time only) ──

export const CourseFormSchema = z.object({
  course_name: z.string().trim().min(1, "Course name is required").max(255),
  degree_level: z.string().trim().min(1, "Degree level is required").max(100),
  campus: z.string().trim().max(255),
  study_mode: z.string().trim().max(100),
  duration: z.string().trim().max(255),
});
export type CourseForm = z.infer<typeof CourseFormSchema>;

const Paragraph = z.string().max(4000).nullable();
export const IntakeDataFormSchema = z.object({
  academic_requirement: Paragraph,
  english_requirement: Paragraph,
  country_specific_requirement: Paragraph,
  required_documents: z.array(z.string().trim().min(1)),
  additional_requirements: Paragraph,
  fees: Paragraph,
  scholarships: z.array(
    z.object({
      name: z.string().trim().min(1, "Scholarship name is required").max(255),
      amount: z.string().max(255).nullable(),
      eligibility: z.string().max(2000).nullable(),
      deadline: NullableDate,
    }),
  ),
  no_scholarship: z.boolean(),
  university_accommodation: Paragraph,
  private_accommodation: Paragraph,
  key_dates: Paragraph,
});

const base = (uid: string) => `/universities/${encodeURIComponent(uid)}`;
const json = (body: unknown): RequestInit => ({
  method: "POST",
  body: JSON.stringify(body),
});

export const IntakePeriodSchema = z.object({
  month: z.number().nullable(),
  term: z.string().nullable().optional(),
  year: z.number(),
  universities: z.number(),
  courses: z.number(),
  intakes: z.number(),
});
export type IntakePeriod = z.infer<typeof IntakePeriodSchema>;

export const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export const INTAKE_TERMS = ["fall", "winter", "spring", "summer"] as const;

/** One intake period: a month and year, or a term and year. */
export type PeriodKey = { month?: number | null; term?: string | null; year: number };

export const periodLabel = (p: PeriodKey): string =>
  p.month ? `${MONTH_NAMES[p.month - 1]} ${p.year}` : `${(p.term ?? "").charAt(0).toUpperCase()}${(p.term ?? "").slice(1)} ${p.year}`;

const periodQuery = (p: PeriodKey): string =>
  p.month ? `month=${p.month}&year=${p.year}` : `term=${encodeURIComponent(p.term ?? "")}&year=${p.year}`;

const periodBody = (p: PeriodKey): { month?: number; term?: string; year: number } =>
  p.month ? { month: p.month, year: p.year } : { term: p.term ?? "", year: p.year };

export const UniversityReviewSchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  ready: z.number(),
  intakes: z.array(
    z.object({
      course_id: z.number(),
      intake_id: z.number(),
      course_name: z.string(),
      degree_level: z.string(),
      notes: z.array(z.string()),
    }),
  ),
  unattached: z.array(z.object({ field: z.string(), text: z.string(), url: z.string() })),
  notes: z.array(z.string()),
  pending_requirements: z.number(),
});
export type UniversityReview = z.infer<typeof UniversityReviewSchema>;

export const IntakeProblemSchema = z.object({
  url: z.string(),
  state: z.string(),
  error_class: z.string().nullable(),
  error_detail: z.string().nullable(),
});
export const UniversityRunStatusSchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  intakes: z.number(),
  run_id: z.number().nullable(),
  run_status: z.string().nullable(),
  counts: z.record(z.number()),
  problems: z.array(IntakeProblemSchema),
  pages: z.array(z.object({ url: z.string(), state: z.string(), outcome: z.string() })),
  staged_chunks: z.number(),
});
export type UniversityRunStatus = z.infer<typeof UniversityRunStatusSchema>;

export const UniversityStartSchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  outcome: z.string(),
  run_id: z.number().nullable(),
  detail: z.string().nullable(),
});

export const coursesApi = {
  workerStatus: () => request(WorkerStatusSchema, "/course-intakes/worker"),
  listIntakePeriods: () => request(z.array(IntakePeriodSchema), "/course-intakes"),
  intakePeriodStatus: (p: PeriodKey) =>
    request(z.array(UniversityRunStatusSchema), `/course-intakes/status?${periodQuery(p)}`),
  intakePeriodReview: (p: PeriodKey) =>
    request(z.array(UniversityReviewSchema), `/course-intakes/review?${periodQuery(p)}`),
  refreshIntakePeriod: (p: PeriodKey) =>
    request(z.array(UniversityStartSchema), "/course-intakes/refresh", json(periodBody(p))),
  listCourses: (uid: string, q: string, limit: number, offset: number) =>
    request(
      CoursePageSchema,
      `${base(uid)}/courses?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`,
    ),
  getCourse: (uid: string, courseId: number) =>
    request(CourseDetailSchema, `${base(uid)}/courses/${courseId}`),
  createCourse: (uid: string, form: CourseForm) =>
    request(CourseSchema, `${base(uid)}/courses`, json(form)),
  updateCourse: (uid: string, courseId: number, form: CourseForm) =>
    request(CourseSchema, `${base(uid)}/courses/${courseId}`, {
      method: "PUT",
      body: JSON.stringify(form),
    }),
  createIntake: (uid: string, courseId: number, start: { month: number } | { term: string }, year: number) =>
    request(
      IntakeSchema,
      `${base(uid)}/courses/${courseId}/intakes`,
      json({
        ...("month" in start ? { intake_month: start.month } : { intake_term: start.term }),
        intake_year: year,
      }),
    ),
  createFromText: (uid: string, body: CourseForm & { text: string; source_url: string | null }) =>
    request(TextImportResultSchema, `${base(uid)}/courses/from-text`, json(body)),
  rewriteIntake: (uid: string, courseId: number, intakeId: number, data: IntakeData) =>
    request(RewriteResultSchema, `${base(uid)}/courses/${courseId}/intakes/${intakeId}/rewrite`, json(data)),
  saveIntakeData: (uid: string, courseId: number, intakeId: number, data: IntakeData) =>
    request(IntakeSchema, `${base(uid)}/courses/${courseId}/intakes/${intakeId}/data`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  setIntakeStatus: (
    uid: string,
    courseId: number,
    intakeId: number,
    status: "active" | "inactive",
    reason: string | null,
  ) =>
    request(IntakeSchema, `${base(uid)}/courses/${courseId}/intakes/${intakeId}/status`, {
      method: "PUT",
      body: JSON.stringify({ status, reason }),
    }),
  intakeHistory: (uid: string, courseId: number, intakeId: number) =>
    request(
      z.array(IntakeHistoryEntrySchema),
      `${base(uid)}/courses/${courseId}/intakes/${intakeId}/history`,
    ),
  pushIntake: (uid: string, courseId: number, intakeId: number) =>
    request(PushResultSchema, `${base(uid)}/courses/${courseId}/intakes/${intakeId}/push`, {
      method: "POST",
    }),

  startDiscovery: (uid: string, baseUrl: string | null) =>
    request(z.object({ task_id: z.string() }), `${base(uid)}/course-sources/discovery`, json({ base_url: baseUrl })),
  getOfficialWebsite: (uid: string) =>
    request(z.object({ url: z.string().nullable() }), `${base(uid)}/course-sources/website`),
  setOfficialWebsite: (uid: string, url: string) =>
    request(z.object({ url: z.string().nullable() }), `${base(uid)}/course-sources/website`, {
      method: "PUT",
      body: JSON.stringify({ url }),
    }),
  discoveryStatus: (uid: string) =>
    request(DiscoveryStatusSchema, `${base(uid)}/course-sources/discovery`),
  listDiscovered: (uid: string, state: string, category: string, limit: number, offset: number) =>
    request(
      DiscoveredUrlPageSchema,
      `${base(uid)}/course-sources/discovered?state=${state}&category=${category}&limit=${limit}&offset=${offset}`,
    ),
  setDiscoveredState: (uid: string, ids: number[], state: "accepted" | "ignored" | "new") =>
    request(
      z.object({ changed: z.number() }),
      `${base(uid)}/course-sources/discovered/state`,
      json({ ids, state }),
    ),
  createRun: (
    uid: string,
    body: { mode: "refresh" | "ingest"; intake_ids?: number[]; month?: number; term?: string; year?: number; page_url?: string; auto?: boolean },
  ) => request(RunSchema, `${base(uid)}/course-sources/runs`, json(body)),
  latestRun: (uid: string) =>
    request(RunSchema.nullable(), `${base(uid)}/course-sources/runs/latest`),
  runItems: (uid: string, runId: number, state: string | null, limit = 200, offset = 0) =>
    request(
      z.array(RunItemSchema),
      `${base(uid)}/course-sources/runs/${runId}/items?limit=${limit}&offset=${offset}${state ? `&state=${state}` : ""}`,
    ),
  resumeRun: (uid: string, runId: number, retrySkipped: boolean) =>
    request(RunSchema, `${base(uid)}/course-sources/runs/${runId}/resume`, json({ retry_skipped: retrySkipped })),
  cancelRun: (uid: string, runId: number) =>
    request(RunSchema, `${base(uid)}/course-sources/runs/${runId}/cancel`, { method: "POST" }),
  pasteRunItem: (uid: string, runId: number, itemId: number, text: string) =>
    request(
      RunItemSchema,
      `${base(uid)}/course-sources/runs/${runId}/items/${itemId}/paste`,
      json({ text }),
    ),
};
