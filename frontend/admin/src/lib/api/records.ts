import { z } from "zod";
import { requestLocal } from "./client";

export const SubmissionDocumentInfoSchema = z.object({
  document_id: z.string(),
  original_filename: z.string(),
  document_type: z.string().nullable(),
  extraction_error: z.string().nullable(),
  uploaded_at: z.string(),
  // migration b3d9f27a5e61 (2026-08-06): null for documents uploaded before it existed.
  file_size_bytes: z.number().nullable(),
});
export type SubmissionDocumentInfo = z.infer<typeof SubmissionDocumentInfoSchema>;

// Passthrough -- this mirrors the full real SubmissionDetail response.
// Fix B (2026-08-01, /records "View profile" panel): the real academic/
// preference fields a student could have answered are now explicitly
// typed here (previously left to passthrough's untyped catch-all) so the
// student-data-only panel can render each one, correctly typed, with its
// own label -- still .passthrough() for anything not listed (e.g.
// ai_reasoning/recommended_university_ids, §9.15-reserved and always
// null/empty today).
export const SubmissionDetailSchema = z
  .object({
    submission_id: z.string(),
    name: z.string(),
    email: z.string(),
    phone: z.string(),
    counsellor_verified: z.boolean(),
    created_at: z.string(),
    documents: z.array(SubmissionDocumentInfoSchema),
    previous_major: z.string().nullable(),
    previous_degree_level: z.string().nullable(),
    cgpa: z.number().nullable(),
    grade_descriptor: z.string().nullable(),
    english_test_type: z.string().nullable(),
    english_test_score: z.number().nullable(),
    work_experience_years: z.number().nullable(),
    nationality: z.string().nullable(),
    current_residence_country: z.string().nullable(),
    budget_annual_gbp: z.number().nullable(),
    desired_degree_level: z.string().nullable(),
    desired_course: z.string().nullable(),
    preferred_countries: z.array(z.string()),
    scholarship_required: z.boolean().nullable(),
    visa_rejection_history: z.array(z.string()),
  })
  .passthrough();
export type SubmissionDetail = z.infer<typeof SubmissionDetailSchema>;

// Admin record-visibility Phase 2 (renamed from "leads" 2026-08-01): one
// row per stored AI recommendation (not per record) -- see the backend's
// RecordListItem docstring for why. path_label/review_status_label/
// confidence_label are the plain-language display_labels.py mapping --
// additive, the raw path/review_status/meets_threshold values are always
// still present too.
export const RecordCandidateSummarySchema = z.object({
  university_name: z.string(),
  meets_threshold: z.boolean(),
  confidence_label: z.string(),
  rank: z.number(),
  justification: z.string(),
  alumni_id: z.string().nullable(),
  // 2026-08-02 real bug fix: which of the 3 matching tiers produced THIS
  // specific candidate -- alumni_id alone can't distinguish a real
  // approved-corpus candidate from a plain fallback one anymore (both null).
  source: z.string(),
  source_label: z.string(),
  // Per-university approve/flag (2026-08-16): master_university_id is what
  // the review action is actually keyed on -- included here so a candidate
  // can be reviewed without re-deriving it from elsewhere. review_status is
  // null (Unreviewed) until a real review row exists for this candidate.
  master_university_id: z.string().nullable(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
});
export type RecordCandidateSummary = z.infer<typeof RecordCandidateSummarySchema>;

export const RecordListItemSchema = z.object({
  ai_response_id: z.number(),
  submission_id: z.string(),
  name: z.string(),
  email: z.string(),
  previous_major: z.string().nullable(),
  desired_degree_level: z.string().nullable(),
  desired_course: z.string().nullable(),
  created_at: z.string(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
  path: z.string(),
  path_label: z.string(),
  opening_message: z.string().nullable(),
  closing_advice: z.string().nullable(),
  improvement_advice: z.string().nullable(),
  data_quality_note: z.string().nullable(),
  ranked_candidates: z.array(RecordCandidateSummarySchema),
});
export type RecordListItem = z.infer<typeof RecordListItemSchema>;

// One server-side page of the Records list (GET /admin/records/page). "all"
// counts records; the other tab counts count recommendations (candidates).
export const RecordListPageSchema = z.object({
  items: z.array(RecordListItemSchema),
  page: z.number(),
  page_size: z.number(),
  total: z.number(),
  total_pages: z.number(),
  tab_counts: z.object({
    all: z.number(),
    unreviewed: z.number(),
    approved: z.number(),
    flagged: z.number(),
  }),
});
export type RecordListPage = z.infer<typeof RecordListPageSchema>;

export type RecordListQuery = {
  page: number;
  pageSize: number;
  tab: "all" | "unreviewed" | "approved" | "flagged";
  search: string;
};

// Feature 2 (2026-08-01): one row PER STUDENT (submission_id), unlike
// RecordListItem's one-row-per-AI-response shape -- see the backend's
// LeadListItem docstring. suggested_universities is names only (no
// confidence/justification, per spec); empty means "No suggestion" either
// because no AI response has ever been stored, or one was stored with zero
// ranked_candidates -- the frontend treats both the same way.
export const LeadListItemSchema = z.object({
  submission_id: z.string(),
  name: z.string(),
  email: z.string(),
  phone: z.string(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
  priority: z.string().nullable(),
  priority_label: z.string(),
  created_at: z.string(),
  suggested_universities: z.array(z.string()),
  document_count: z.number(),
});
export type LeadListItem = z.infer<typeof LeadListItemSchema>;

// One server-side page of the Leads list (GET /admin/leads/page): the rows plus
// the counts the page used to derive in the browser from the full list.
export const LeadListPageSchema = z.object({
  items: z.array(LeadListItemSchema),
  page: z.number(),
  page_size: z.number(),
  total: z.number(),
  total_pages: z.number(),
  tab_counts: z.object({
    all: z.number(),
    unreviewed: z.number(),
    approved: z.number(),
    flagged: z.number(),
  }),
  stats: z.object({
    total: z.number(),
    unreviewed: z.number(),
    high_priority: z.number(),
    flagged: z.number(),
    approved: z.number(),
  }),
});
export type LeadListPage = z.infer<typeof LeadListPageSchema>;

export type LeadListQuery = {
  page: number;
  pageSize: number;
  tab: "all" | "unreviewed" | "approved" | "flagged";
  priority: "all" | "high" | "low";
  sort: "created_at" | "priority";
  dateFrom: string;
  dateTo: string;
  search: string;
};

// Delete Lead — immediate hard delete of the student_submissions row +
// everything that cascades from it (recommendations, AI responses,
// candidate reviews, contact, documents, approved-corpus rows -- Pinecone
// vector deleted first). Gated by the separate, narrower leads:delete
// permission, not leads:review.
export const DeleteStudentSubmissionReportSchema = z.object({
  submission_id: z.string(),
  approved_corpus_vectors_deleted: z.number(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type DeleteStudentSubmissionReport = z.infer<typeof DeleteStudentSubmissionReportSchema>;

// Per-university approve/flag (2026-08-16), replacing the old whole-response
// ReviewAiResponseResponse -- keyed on (ai_response_id, master_university_id).
export const CandidateReviewResponseSchema = z.object({
  ai_response_id: z.number(),
  master_university_id: z.string(),
  review_status: z.string(),
  review_status_label: z.string(),
});
export type CandidateReviewResponse = z.infer<typeof CandidateReviewResponseSchema>;

export const recordsApi = {
  // student_submissions (2026-07-31): via this app's own proxy routes, not
  // the real backend directly -- see requestLocal's comment above.
  // (listSubmissions was removed with the /submissions page, Feature 3
  // 2026-08-01 -- /leads now covers document access via getSubmission
  // below + DocumentsPanel, and the underlying backend endpoints are
  // untouched.)
  getSubmission: (submissionId: string) =>
    requestLocal(SubmissionDetailSchema, `/api/submissions/${submissionId}`),

  // Admin record-visibility Phase 2 (renamed from "leads" 2026-08-01) --
  // same proxy-route reasoning as above.
  listRecords: () => requestLocal(z.array(RecordListItemSchema), "/api/records"),
  // Server-side paged/filtered/counted Records list -- what the Records page uses.
  listRecordsPage: (q: RecordListQuery) => {
    const params = new URLSearchParams({
      page: String(q.page),
      page_size: String(q.pageSize),
      tab: q.tab,
    });
    if (q.search) params.set("search", q.search);
    return requestLocal(RecordListPageSchema, `/api/records/page?${params.toString()}`);
  },
  // Per-university approve/flag (2026-08-16) -- replaces the old whole-
  // response reviewAiResponse.
  reviewCandidate: (
    aiResponseId: number,
    masterUniversityId: string,
    reviewStatus: "approved" | "flagged",
  ) =>
    requestLocal(
      CandidateReviewResponseSchema,
      `/api/ai-responses/${aiResponseId}/candidates/${encodeURIComponent(masterUniversityId)}/review`,
      {
        method: "PATCH",
        body: JSON.stringify({ review_status: reviewStatus }),
      },
    ),

  // Feature 2 (2026-08-01): lead-management list -- distinct page/data
  // shape from /records, same proxy-route reasoning.
  listLeads: () => requestLocal(z.array(LeadListItemSchema), "/api/leads"),
  // Server-side paged/filtered/counted Leads list -- what the Leads page uses.
  listLeadsPage: (q: LeadListQuery) => {
    const params = new URLSearchParams({
      page: String(q.page),
      page_size: String(q.pageSize),
      tab: q.tab,
      priority: q.priority,
      sort: q.sort,
    });
    if (q.dateFrom) params.set("date_from", q.dateFrom);
    if (q.dateTo) params.set("date_to", q.dateTo);
    if (q.search) params.set("search", q.search);
    return requestLocal(LeadListPageSchema, `/api/leads/page?${params.toString()}`);
  },
  // Delete Lead -- immediate hard delete, Pinecone-first for any
  // approved-corpus rows; same proxy-route reasoning as listLeads above.
  deleteLead: (submissionId: string) =>
    requestLocal(DeleteStudentSubmissionReportSchema, `/api/leads/${submissionId}`, {
      method: "DELETE",
    }),
};
