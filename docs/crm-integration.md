# CRM Integration Reference

This is the complete reference for an external CRM integration consuming
student leads/records and updating recommendation review status. All
endpoints below are implemented in
`backend/app/api/routes/student_submissions.py`.

---

## 1. Authentication

**As of the 2026-08-03 admin-RBAC migration, this document covers TWO
separate auth mechanisms, not one — which one applies depends on the
endpoint.** `/crm/*` and `/submissions/*/verify` are unchanged; every
`/admin/*` endpoint moved off the shared secret onto real per-user sessions.

### 1a. `/crm/*` and `PATCH /submissions/{id}/verify` — shared secret (unchanged)

```
X-Shared-Secret: <the secret value>
```

**Do not confuse the header name with the environment variable name.**
The secret's value is configured server-side via the `CRM_SHARED_SECRET`
environment variable (`backend/.env`), but `CRM_SHARED_SECRET` is **not**
a header name — it is only the name of the env var on the server that
populates the expected secret. The header your integration actually sends
is `X-Shared-Secret`.

- Missing or wrong value → `401 Unauthorized`
- Secret not configured on the server at all → `503 Service Unavailable`

**This secret must only ever be sent server-to-server.** Never call any
endpoint in this document directly from browser-side JavaScript — that
would expose the secret to anyone who opens devtools. If a CRM has a
browser-facing UI, it must proxy these calls through its own backend.

### 1b. Every `/admin/*` endpoint — real per-user session, NOT the shared secret

`GET /admin/submissions`, `GET /admin/submissions/{id}`,
`GET /admin/submissions/{id}/documents/{id}`, `GET /admin/records`,
`GET /admin/leads`, and `PATCH /admin/ai-responses/{id}/review` all require
a logged-in admin session instead:

1. `POST /admin-auth/login` with a real admin email/password returns a
   `session_token` in the JSON response body (`backend/app/api/routes/admin_auth.py`).
2. Every subsequent `/admin/*` call must send that token as:
   ```
   x-admin-session: <session_token>
   ```
   (a missing/expired/unknown token, or an account since disabled, all
   collapse to the same `401`, deliberately not distinguished —
   `backend/app/core/admin_auth.py::get_current_admin_user`.)
3. The token is further scoped by a specific permission per endpoint (real
   per-route `Depends(require_permission(...))`, not one blanket "is an
   admin" check) — see the table in §2 for exactly which permission each
   endpoint needs. A valid session missing the required permission gets
   `403 Forbidden`, not `401`.

The admin panel's own browser UI never talks to this API directly — its
Next.js server proxies these calls and wraps the session token in its own
HttpOnly cookie for the browser (see DEPLOY.md). A CRM/external integration
calling `/admin/*` directly does its own login + `x-admin-session` handling,
same server-to-server-only posture as the shared secret above — this token
must never reach browser-side JavaScript either.

`X-Shared-Secret` **does not work** on any `/admin/*` endpoint — sending it
alone gets a `401` from the session check, since these routes no longer
look at that header at all.

---

## 2. Endpoint reference

| Method & Path | Purpose | Use when | Auth (§1) |
|---|---|---|---|
| `GET /crm/submissions/{submission_id}` | Full joined record: personal info, documents, extracted info, AI recommendations | External CRM needs everything about one student in one call | shared secret |
| `GET /crm/submissions/{submission_id}/documents/{document_id}` | Download one raw uploaded file | Need the actual file bytes (PDF/DOCX/etc.) for one document | shared secret |
| `POST /crm/matches` | Live-invoke the matching engine on a CRM-supplied profile, full-depth result returned immediately | The CRM wants a real recommendation for a profile right now, not a read of a past widget submission | shared secret |
| `PATCH /submissions/{submission_id}/verify` | Set `counsellor_verified` on the whole record | Marking a record as counsellor-reviewed at the record level (not per-recommendation) | shared secret |
| `GET /admin/submissions` | List all submissions, summary view | Building an admin-style submissions list | session, `records:read` |
| `GET /admin/submissions/{submission_id}` | Same as `GET /crm/submissions/{submission_id}` | Admin-namespace equivalent of the CRM read call | session, `records:read` |
| `GET /admin/submissions/{submission_id}/documents/{document_id}` | Same as the `/crm` document download | Admin-namespace equivalent of the CRM document download | session, `records:read` |
| `GET /admin/records` | List all AI recommendations, one row per recommendation run | Auditing/reviewing individual recommendation runs | session, `records:read` |
| `GET /admin/leads` | List all students, one row per student | Lead-management / follow-up triage | session, `leads:read` |
| `PATCH /admin/ai-responses/{ai_response_id}/review` | Approve or flag ONE stored recommendation | Reviewing a specific AI recommendation | session, `leads:review` |

---

## 3. `/admin/leads` vs `/admin/records` — which one to use

These look similar but answer different questions. Both are real, current
endpoints — neither is deprecated.

- **`/admin/records`** → one row **per stored AI recommendation run**
  (`RecordListItem`). If a student retried the matching engine, that's
  multiple rows, each independently reviewable/approvable. Use this when
  you need to **audit or review individual recommendations** — this is
  the dataset the approve/flag endpoint and the approved-recommendation
  corpus operate on.
- **`/admin/leads`** → one row **per student** (`LeadListItem`), regardless
  of how many times matching was run. Only the most recent AI response is
  consulted for a lightweight `suggested_universities` list (names only,
  no scoring/justification). Use this when you need a **contact/follow-up
  list of people**, not a log of recommendation runs.

Rule of thumb: **per-person triage → `/admin/leads`. Per-run audit →
`/admin/records`.**

---

## 4. Endpoint details, real request/response shapes, and examples

### `GET /crm/submissions/{submission_id}`

Full joined record for one student — personal info, raw document
metadata, and every stored AI recommendation for this submission.

```bash
curl -H "X-Shared-Secret: $CRM_SECRET" \
  https://api.example.com/crm/submissions/sub-00206818f20a
```

Response (`SubmissionDetail`):

```json
{
  "submission_id": "sub-00206818f20a",
  "previous_major": "Computer Science",
  "previous_degree_level": "BSc",
  "cgpa": 3.6,
  "grade_descriptor": null,
  "english_test_type": "IELTS",
  "english_test_score": 6.5,
  "work_experience_years": 1.5,
  "publications_count": 0,
  "visa_rejection_history": [],
  "previous_education_fully_english": false,
  "moi_accepted": true,
  "cgpa_scale": 4.0,
  "desired_degree_level": "MSc",
  "desired_course": "Data Science",
  "budget_annual_gbp": 18000.0,
  "preferred_countries": ["United Kingdom"],
  "intake_preference": "September 2027",
  "scholarship_required": false,
  "nationality": "Bangladesh",
  "current_residence_country": "Bangladesh",
  "priority": "high",
  "ai_reasoning": null,
  "ai_model_used": null,
  "recommended_university_ids": [],
  "counsellor_verified": false,
  "created_at": "2026-08-01T14:22:03Z",
  "name": "Ayesha Rahman",
  "email": "ayesha@example.com",
  "phone": "+8801700000000",
  "consent_to_contact": true,
  "documents": [
    {
      "document_id": "doc-4f2741d944cd",
      "original_filename": "transcript.pdf",
      "document_type": "transcript",
      "extraction_error": null,
      "uploaded_at": "2026-08-01T14:20:11Z"
    }
  ],
  "ai_responses": [
    {
      "ai_response_id": 812,
      "created_at": "2026-08-01T14:22:41Z",
      "review_status": "approved",
      "review_status_label": "Approved",
      "path": "alumni_precedent",
      "path_label": "Based on a similar student's outcome",
      "opening_message": "Thanks for sharing your background, Ayesha...",
      "closing_advice": "Focus your applications on the top two options below.",
      "improvement_advice": null,
      "data_quality_note": null,
      "ranked_candidates": [
        {
          "university_name": "University of Wolverhampton",
          "meets_threshold": true,
          "confidence_label": "Strong match",
          "rank": 1,
          "justification": "Your CGPA and IELTS score both clear this program's real requirements...",
          "alumni_id": "alm-87002b2a7c7d",
          "source": "alumni",
          "source_label": "Based on a similar student's outcome"
        }
      ]
    }
  ]
}
```

> `ai_reasoning`, `ai_model_used`, and `recommended_university_ids` are
> **reserved fields, not yet built** — see §6. They will always be
> `null`/`[]` today; do not rely on them.

---

### `GET /crm/submissions/{submission_id}/documents/{document_id}`

Streams the original uploaded file back as raw bytes (not JSON).

```bash
curl -H "X-Shared-Secret: $CRM_SECRET" \
  https://api.example.com/crm/submissions/sub-00206818f20a/documents/doc-4f2741d944cd \
  -o transcript.pdf
```

Response: raw file bytes, with:
```
Content-Disposition: attachment; filename="transcript.pdf"
```
and the original file's real `Content-Type` (e.g. `application/pdf`).

The `/admin/submissions/{submission_id}/documents/{document_id}` route
returns the identical shape — same underlying file, different namespace.

---

### `POST /crm/matches`

Runs the live matching engine on a profile the CRM supplies directly
(same shape `StudentProfilePayload` — see `/widget/submit-profile`'s own
docs) and returns the result immediately, at **full depth** (every
candidate's complete, itemized breakdown) — no locking, no email gate, no
PDF report. This is the only endpoint that runs the matcher live for a
CRM-originated profile; `GET /crm/submissions/{submission_id}` only reads
a result the *widget* already computed and stored.

```bash
curl -X POST -H "X-Shared-Secret: $CRM_SECRET" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Ayesha Rahman",
    "email": "ayesha@example.com",
    "phone": "+8801700000000",
    "previous_major": "Computer Science",
    "previous_degree_level": "BSc",
    "desired_degree_level": "masters",
    "priority": "high"
  }' \
  https://api.example.com/crm/matches
```

Response (`MatchResult`, full depth):

```json
{
  "path": "alumni_precedent",
  "ranked_candidates": [
    {
      "university_name": "University of Wolverhampton",
      "meets_threshold": true,
      "rank": 1,
      "justification": "Your CGPA and IELTS score both clear this program's real requirements...",
      "alumni_id": "alm-87002b2a7c7d",
      "source": "alumni",
      "apply_url": "https://wlv.ac.uk/apply",
      "scholarship_available": null
    }
  ],
  "opening_message": "Thanks for sharing your background, Ayesha...",
  "closing_advice": "Focus your applications on the top option below.",
  "improvement_advice": null,
  "data_quality_note": null,
  "reasoning_error": null,
  "message": null
}
```

Optionally supply `submission_id` in the request body to also persist this
run to `student_submission_ai_responses` (so it shows up in
`/admin/records`/`/admin/leads` the same way a widget-originated search
does) — omit it and nothing is persisted, the result is returned and
forgotten.

---

### `PATCH /submissions/{submission_id}/verify`

Sets `counsellor_verified` on the **whole record** — a coarser,
record-level flag, distinct from the per-recommendation `review_status`
set by the `/review` endpoint below. Shared between CRM and admin panel.

```bash
curl -X PATCH -H "X-Shared-Secret: $CRM_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"counsellor_verified": true}' \
  https://api.example.com/submissions/sub-00206818f20a/verify
```

Response (`VerifyResponse`):

```json
{
  "submission_id": "sub-00206818f20a",
  "counsellor_verified": true
}
```

---

### `GET /admin/submissions`

Summary list of every submission. Requires `records:read` (§1b).

```bash
curl -H "x-admin-session: $ADMIN_SESSION_TOKEN" \
  https://api.example.com/admin/submissions
```

Response (`list[SubmissionSummary]`):

```json
[
  {
    "submission_id": "sub-00206818f20a",
    "name": "Ayesha Rahman",
    "email": "ayesha@example.com",
    "counsellor_verified": false,
    "consent_to_contact": true,
    "created_at": "2026-08-01T14:22:03Z",
    "stale": false
  }
]
```

`stale` is computed at query time (unverified **and** older than 60 days)
— it is never a stored column, so it can't drift out of date.

---

### `GET /admin/submissions/{submission_id}`

Identical response shape to `GET /crm/submissions/{submission_id}` (see
above) — same underlying data, admin namespace.

---

### `GET /admin/records`

One row **per stored AI recommendation run** — see §3 for when to use
this over `/admin/leads`. Requires `records:read` (§1b).

```bash
curl -H "x-admin-session: $ADMIN_SESSION_TOKEN" \
  https://api.example.com/admin/records
```

Response (`list[RecordListItem]`):

```json
[
  {
    "ai_response_id": 812,
    "submission_id": "sub-00206818f20a",
    "name": "Ayesha Rahman",
    "email": "ayesha@example.com",
    "previous_major": "Computer Science",
    "desired_degree_level": "MSc",
    "desired_course": "Data Science",
    "created_at": "2026-08-01T14:22:41Z",
    "review_status": "approved",
    "review_status_label": "Approved",
    "path": "alumni_precedent",
    "path_label": "Based on a similar student's outcome",
    "opening_message": "Thanks for sharing your background, Ayesha...",
    "closing_advice": "Focus your applications on the top two options below.",
    "improvement_advice": null,
    "data_quality_note": null,
    "ranked_candidates": [
      {
        "university_name": "University of Wolverhampton",
        "meets_threshold": true,
        "confidence_label": "Strong match",
        "rank": 1,
        "justification": "Your CGPA and IELTS score both clear this program's real requirements...",
        "alumni_id": "alm-87002b2a7c7d",
        "source": "alumni",
        "source_label": "Based on a similar student's outcome"
      },
      {
        "university_name": "University Of Solent",
        "meets_threshold": true,
        "confidence_label": "Strong match",
        "rank": 2,
        "justification": "A previously approved, similar student's recommendation for this program matches your profile closely...",
        "alumni_id": null,
        "source": "approved_corpus",
        "source_label": "Based on a similar student's counsellor-approved recommendation"
      },
      {
        "university_name": "University of Greenwich",
        "meets_threshold": false,
        "confidence_label": "Worth exploring",
        "rank": 3,
        "justification": "This program broadly matches your subject area and desired degree level...",
        "alumni_id": null,
        "source": "fallback",
        "source_label": "Based on matching the student's profile against university data"
      }
    ]
  }
]
```

`path` is one of: `"alumni_precedent"`, `"approved_prior_suggestion"`,
`"university_fallback"`, `"no_match"`. Each candidate's `source` is one
of `"alumni"`, `"approved_corpus"`, `"fallback"` and its `source_label` is
a matching human-readable string — a single response can legitimately mix
all three source types.

---

### `GET /admin/leads`

One row **per student** — see §3 for when to use this over
`/admin/records`. Requires `leads:read` (§1b).

```bash
curl -H "x-admin-session: $ADMIN_SESSION_TOKEN" \
  https://api.example.com/admin/leads
```

Response (`list[LeadListItem]`):

```json
[
  {
    "submission_id": "sub-00206818f20a",
    "name": "Ayesha Rahman",
    "email": "ayesha@example.com",
    "phone": "+8801700000000",
    "review_status": "approved",
    "review_status_label": "Approved",
    "priority": "high",
    "priority_label": "High",
    "created_at": "2026-08-01T14:22:03Z",
    "suggested_universities": [
      "University of Wolverhampton",
      "University Of Solent",
      "University of Greenwich"
    ]
  }
]
```

`suggested_universities` is names only — no confidence or justification.
An empty list means either no AI response has ever been stored for this
student, or one was stored with zero ranked candidates (e.g. a genuine
`no_match` with no near-miss universities either); both render the same
way, since the distinction isn't actionable for lead triage.
`priority` of `null` displays as `"Low"` (the safe, non-urgent default) —
this is a display simplification only, never written back as a real
stored `"low"` answer.

---

### `PATCH /admin/ai-responses/{ai_response_id}/review`

Approve or flag **one specific recommendation run** — distinct from the
record-level `/verify` endpoint above. Requires `leads:review` (§1b).

```bash
curl -X PATCH -H "x-admin-session: $ADMIN_SESSION_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"review_status": "approved"}' \
  https://api.example.com/admin/ai-responses/812/review
```

Request body — `review_status` must be exactly `"approved"` or
`"flagged"` (no other values accepted):

```json
{ "review_status": "approved" }
```

Response (`ReviewAiResponseResponse`):

```json
{
  "ai_response_id": 812,
  "submission_id": "sub-00206818f20a",
  "review_status": "approved",
  "review_status_label": "Approved"
}
```

**Side effects (fire-and-forget — nothing your integration needs to wait
for or handle):**

- Approving (`"approved"`) triggers a background task that syncs this
  recommendation's candidates into the approved-recommendations corpus,
  which future matching runs can draw on as a third matching tier.
- Flagging (`"flagged"`) triggers a background task that orphans any
  corpus rows a *prior* approval of this same response already synced,
  so a now-disavowed recommendation stops influencing future matches.

Both background tasks run **after** this endpoint's response is already
returned to you, and neither one's success or failure changes the
response above. There is nothing to poll or await — the `200` response
means the review status itself was saved; the corpus sync/orphan is a
best-effort side effect that happens independently.

---

## 5. Fields that are reserved but not yet built

`SubmissionDetail.ai_reasoning`, `SubmissionDetail.ai_model_used`, and
`SubmissionDetail.recommended_university_ids` are placeholders for a
future mechanism and are **always `null`/`[]` today, on every real
record**. They are not populated by the matching engine currently in use.
**Do not build any integration logic against these three fields** — the
real, populated recommendation data for a submission is
`ai_responses[]` (via `SubmissionDetail`) or the equivalent list rows
from `/admin/records`.

---

## 6. Quick reference

| Field / concept | Real meaning |
|---|---|
| `review_status` (per AI response) | `null` = unreviewed, `"approved"`, `"flagged"` |
| `counsellor_verified` (per submission) | separate, record-level flag — not the same as `review_status` |
| `path` | which matching tier produced the whole response |
| `source` (per candidate) | which matching tier produced that one candidate — can differ within a single response |
| `priority` | `"high"` or `null`/`"low"` — display always shows `null` as `"Low"` |
