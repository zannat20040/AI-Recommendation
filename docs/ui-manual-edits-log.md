# UI manual-edits log — 2026-08-06

Real record of a manual (non-agent) styling/layout pass the user made on top of
the admin panel's Genesis Navy redesign, captured as of checkpoint commit
`fbb61a5` (parent: `6bd1ffa`). This log describes what changed and why it
plausibly changed, based on a real `git diff` — it does not judge whether
anything broke; see the separate functional-audit report for that.

Scope of the manual edit: `frontend/admin/src/app/layout.tsx`,
`frontend/admin/src/app/page.tsx`, `frontend/admin/src/app/universities/[id]/page.tsx`,
`frontend/admin/src/components/RouteGuard.tsx`, and a new
`frontend/admin/src/components/TopBar.tsx` — 2,053 insertions / 747 deletions
total. `tsc --noEmit` and the full backend test suite (999 tests) both pass
against this exact state.

## `layout.tsx` + new `TopBar.tsx` (shared top bar extraction)

- The sticky top bar (breadcrumb + notification bell) that previously lived
  inline inside `page.tsx` (the Universities list page only) has been
  extracted into a new shared component, `TopBar.tsx`, and a
  `BreadcrumbProvider` context (`useBreadcrumb()` hook: `{ crumb, setCrumb }`).
- `layout.tsx` now wraps the whole app in `BreadcrumbProvider` and renders
  `<TopBar />` above `{children}` inside `<main>`, so every gated page gets
  the same sticky breadcrumb/bell bar, not just `/`.
- `TopBar`'s own breadcrumb label defaults via a `guessCrumb(pathname)`
  helper (Universities/Alumni/Records/Leads/Settings by path prefix); a page
  can override it for real via `useBreadcrumb().setCrumb(...)`, but nothing
  in the current diff calls `setCrumb` from `/universities/[id]` yet — that
  page's breadcrumb currently falls back to `guessCrumb`'s empty string for
  any `/universities/...` path.
- The notification bell in the new shared `TopBar` is unchanged in behavior
  from before (a plain, unwired `<button>`, no `onClick`) — but it now shows
  the reference design's red "unread" dot again, which the original build
  had deliberately left off (see project memory: the dot was omitted
  specifically because there's no real notification system behind it).

## `RouteGuard.tsx`

- Small, additive change: `/` and `/universities/[id]` are now exempted from
  the standard `mx-auto max-w-6xl px-6 py-8 sm:px-8` padded shell every other
  gated page still gets, returning children directly instead. This is
  necessary for the new shared `TopBar` + these two pages' own full-bleed
  container styles to actually reach the edges.

## `page.tsx` (Universities list)

- `chunkCountItems`/`ContentSummary` were rewritten from Tailwind-class
  pill components to inline `style={{...}}` objects with the same literal
  reference hex values already established (`#0F7A5A` live, `#96620A`
  flagged, `#2563C9` WEB, `#DB2777` PDF).
- Real, notable behavior change: the rewritten `chunkCountItems` only ever
  produces up to 4 pills now — **live, flagged, WEB (sources), PDF** — the
  prior version's **staging, superseded, orphaned, and purge-retry** pills
  are gone from this function entirely. Those chunk states still exist in
  the real data (`UniversitySummary.chunks`); they're just no longer
  surfaced anywhere on this row.
- The sticky top bar's own markup was removed from this file (now lives in
  the shared `TopBar`, see above); the page's own content container was
  rewritten to an inline-style `maxWidth: 1280px` wrapper matching the
  reference's literal value instead of the Tailwind utility classes used
  before.
- Every top-level function (`UniversityRow`, `IconActionButton`,
  `SquareIconButton`, `CreateUniversityCard`, `EmptyState`, `hexToRgba`) is
  still present, same names, same relative order — this file's real
  structure looks intact; the edit here reads as a styling-only pass.

## `universities/[id]/page.tsx` (detail page) — the largest change, 2,409 lines

- Four shared helper components/functions from the prior build —
  `ActionButton`, `CardHeader`, `fieldInputClasses`, `FieldStatus` — no
  longer exist as named top-level functions. Spot-checking the header
  action buttons (Get latest data/Publish updates/Clean up/Delete) shows
  their real `onClick` handlers and `api.*()` calls inlined directly into
  raw `<button>` JSX with `style={{...}}` matching the reference's literal
  small-button values (`#D6DEEF` border, `#17356E` text, etc.) — i.e. this
  reads as "inlined the shared wrapper, kept the real logic," not "deleted
  the button," but the log records the structural change plainly since a
  shared-component removal is exactly the kind of edit worth double-checking
  functionally (see the audit report).
- Confirmed via a real diff (not inference): the exact set of real backend
  calls this page makes — `api.scrape`, `api.cutover`, `api.purge`,
  `api.deleteUniversity`, `api.updateRequirements`, `api.removeExcelData`,
  `api.uploadPdf`, `api.removePdf`, `api.restorePdf`, `api.listSections`,
  `api.selectSections`, `api.removeSection`, `api.restoreSection`,
  `api.removeUrl` (×2), `api.restoreUrl`, `api.discoverLinks`,
  `api.addWhitelistUrls`, `api.resolveDeltaField` — is byte-identical
  before and after, same call count for every one. Nothing was added or
  removed from this set.
- `SectionReviewPanel` gained a new `onClose: () => void` prop it didn't
  have before — a real addition (an explicit way to dismiss the PDF-section
  review panel), not a removal.
- A `RecordSnapshotCard` component (Record details / Data completeness /
  Sources — added in the previous agent session, then explicitly asked to
  be removed) is confirmed absent from the current file, consistent with
  that earlier removal request, not a side effect of this manual edit.

## What this log does NOT establish

Whether every real action is still reachable and clickable end-to-end (the
button rendered, wired to the right handler, not hidden behind a broken
conditional, etc.) is a runtime question a text diff can't fully answer —
that's what the separate Phase 3 functional audit (real Playwright checks
against the running app) covers.
