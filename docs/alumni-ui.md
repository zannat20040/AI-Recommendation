# Alumni Admin UI

Reference for `frontend/admin/src/app/alumni/page.tsx` (2026-08 redesign). Read this before
touching the page so real gotchas already hit here don't get reintroduced.

## Structure

Single-file page, no separate `BatchTable`/`BatchCard` components (that split existed pre-redesign
and is gone). Two top-level pieces:

- `AlumniPage` — tabs (All/Awaiting review/Stored/Profile deleted), search, pagination, the two
  batch cards ("Awaiting review", "Recently stored"), and a shared `renderBatchRow(batch)` that
  both cards use for every row.
- `ReviewModal` — the review-profile step and the map-outcome step for a single batch.

`RouteGuard` exempts `/alumni` from the standard `mx-auto max-w-6xl px-6 py-8` padded shell (same
exemption as `/` and `/universities/[id]`) so this page owns its own full-bleed container.

## `review_status` — real values, not "pending"

The backend (`docs/schema.sql`) only ever writes `pending_review | reviewed | stored` to
`alumni_batches.review_status`. There is no bare `"pending"` value. Any UI logic keyed off
`batch.review_status === "pending"` is always false and silently breaks the Review button, the
status pill, and the discard-confirmation branch — this exact bug shipped once already. Gate
"not yet stored" logic on `batch.review_status !== "stored"`, not on a specific pending sub-state.

## Per-field provenance (`field_sources`)

Every input in the review step must pass `source={batch.field_sources.<field>}`, not a hardcoded
`null` — this renders the upload-id/conflict tag under each field (`FieldSourceTag`) so an admin
can see which document a value came from and whether two documents disagreed. Dropping this is an
easy silent regression during a restyle since the field still renders fine without it.

## Responsive table pattern

Each batch table wraps its header + rows in `overflow-x: auto` with an inner `min-width` floor, so
tight combinations (e.g. Review + Retry-merge + Add + Discard all shown at once) scroll within the
card instead of overflowing the page. 2026-10, real request: every column (including "Files")
always renders, at every width — an earlier pass hid it below the `sm:` breakpoint, but the real
preference is "the full table, just horizontally scrollable," not fewer columns on a narrow screen.

**Gotcha**: the page root is a column flexbox (`display: flex; flexDirection: column`). Flex items
default to `min-width: auto`, which lets a card grow to fit its widest descendant instead of
letting the nested `overflow-x: auto` region scroll — the card itself needs `minWidth: 0` or the
horizontal scroll silently turns into content clipped at the viewport edge instead of being
reachable. Both batch-table cards set this; keep it if you touch their outer `<div>`.

## Permanently discarding a stored-then-profile-deleted batch

A stored batch whose profile was later deleted (`review_status === "stored" && !alumni_id`) used
to have no discard/delete button at all — that was a deliberate design decision (matching
pre-redesign behavior), not a missing feature. **Reversed 2026-08-15**: the only way out of that
state was confirming a fresh outcome via "Add files" → Review, but that reopens the SAME
`batch_id` and re-merges from EVERY `alumni_staging` row ever attached to it
(`app.services.alumni_intake._run_and_persist_merge` selects the full set, not just newly-added
files) — a real, live-verified bug where documents from *before* the profile deletion silently
resurface into the new merge. Real repro: store a batch (real `alumni_profiles` row + Pinecone
vector), hard-delete the profile, `add_documents()` with one new file — the merge call included
both the old and new documents, not just the new one.

`purge_alumni_batch()` (`app/services/alumni.py`) closes this: a real hard delete of the
`alumni_batches` row (cascades `alumni_staging` automatically, `ON DELETE CASCADE`), blocked with
`BatchStillLinkedError` while `alumni_id` is still set (the profile must be deleted first, same
dependency order the profile-delete unlink already establishes). Route: `DELETE
/alumni/batch/{batch_id}/purge`. `BatchRow.tsx` shows a "Permanently discard" button specifically
in this terminal state (`profileDeleted`), with a real confirm dialog — it does not touch the
"Add files" → Review path, which still exists as the *other* way out for anyone who genuinely
wants to re-store this batch under a fresh outcome despite the resurrection risk.

## Telling batches apart with multiple staff uploading (`uploaded_by`, 2026-10)

Real gap: before a batch is reviewed, `uniInfo()` (`BatchRow.tsx`) has no outcome to show yet, so
every unreviewed row used to render the identical generic title — indistinguishable if two staff
(or one staff uploading two zips back to back) landed in the list at the same time.
`original_filename` doesn't help either: the student's email embedded in the original zip's
filename is already redacted to the literal, identical string `"[EMAIL]"` (`app/services/pii.py`)
*before* it's ever stored — confirmed deliberate, not something to "fix" by exposing it, even in
this internal admin UI.

Two real, independent pieces this session added instead:
- **Title**: an unreviewed batch's title is now `Uploaded <seconds-precision timestamp>` (derived
  from `created_at`, always present, genuinely distinct even for two batches created seconds
  apart) instead of the old generic placeholder.
- **Attribution**: `alumni_batches.uploaded_by` (migration `f85e931e6b05`, FK to
  `admin_users.user_id`, `ON DELETE SET NULL`) is set once, only by `bulk_upload`/
  `bulk_upload_zip` (whichever call actually creates the `batch_id`) — a later `add_documents()`
  call on an existing batch never touches it, so it always reflects who *started* the batch, not
  who most recently appended to it. The zip-upload path runs through Celery
  (`process_alumni_zip_upload`), so `uploaded_by` travels through `apply_async`'s task args the
  same way `password` already does — the worker process has no HTTP request to read it from.
  `StagedBatch.uploaded_by_email` (resolved server-side via a `LEFT JOIN admin_users`, never a
  separate frontend fetch) is what `BatchRow.tsx` actually renders as a small badge, and what the
  "My uploads" toggle (`BatchTabsAndSearch.tsx`) filters on — compared against
  `usePermissions().email` (the current session's own identity, already fetched once per app-shell
  mount for RBAC), not a user id, since the frontend's `/admin-auth/me` response never exposed one.
