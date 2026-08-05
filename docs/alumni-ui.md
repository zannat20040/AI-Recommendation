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
card instead of overflowing the page. The "Documents"/"Extracted" columns hide below the `sm:`
breakpoint (`hidden sm:block`) — secondary info already visible once a row is expanded.

**Gotcha**: the page root is a column flexbox (`display: flex; flexDirection: column`). Flex items
default to `min-width: auto`, which lets a card grow to fit its widest descendant instead of
letting the nested `overflow-x: auto` region scroll — the card itself needs `minWidth: 0` or the
horizontal scroll silently turns into content clipped at the viewport edge instead of being
reachable. Both batch-table cards set this; keep it if you touch their outer `<div>`.

## Terminal states have no action button

A stored batch whose profile was later deleted (`review_status === "stored" && !alumni_id`) gets
no discard/delete button at all — that's intentional, matching the pre-redesign behavior, not a
missing feature. The only way out of that state is confirming a fresh outcome (creates a new
record) via "Add files" → Review.
