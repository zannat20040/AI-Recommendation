# Refactor report (2026-12-08)

State of the "Full Refactor" brief: what is done, the measured effect, what was removed, and
what is left and why. Detailed measurements are in `MEASURE.md`.

## Before and after

All on the same Windows laptop. Search times used real Gemini and Pinecone with a made-up
student; load-test times used fake services.

| What | Before | After |
|---|---|---|
| First search after a server start | 66.7s | 14.3s |
| New search, running server | 24.5s | about 9-10s |
| 100 searches at the same moment | all timed out | all answered, median 15s |
| Sidebar counts, on every admin page change | 7 requests, 402 KB, 1518 ms | 1 request, 0.1 KB, 44 ms |
| A university's course list (download / time) | 4651 KB / 270 ms | 51 KB / 16 ms |
| Gemini calls with 12 keys | capacity of one key | capacity of all keys |
| Backend image, no cache | 3m 23s, 726 MB | 2m 10s, 696 MB |
| Admin build | 90.5s | 64s |
| Widget build, `widget.js` | 164.7 kB | 164.7 kB (unchanged) |

The build-time differences are within what network speed and caching can explain on this
machine; no change was made to speed builds up. Admin page load times in a browser were never
measured, because that needs a real admin login.

## Where the work is

All of it was merged into `main` on 2026-12-08. The intake-based course feature
(`feature/intake-one-click`) is separate and not merged.

## Confirmed by the owner (2026-12-08)

- The 12 Gemini keys are from two accounts and each key is in its own project, so each has its
  own limit.
- Production is deployed by a Dokploy webhook on a push to `main`. The GitHub deploy workflow
  is not the deploy path and only warns that its secrets are missing.

## Needs permission later

- **Upgrades.** A build without the lock file would have taken ten new major versions
  (google-genai 3, Pinecone 10, redis 8, pypdf 7, Pillow 13, reportlab 5 and others). None was
  adopted. Next.js 16, TypeScript 7, Zod 4, Vite 8 and Preact 11 are also available. Each
  needs the owner's permission.

## Removed

- A duplicate Pinecone lookup and chunk fetch in the search path.
- Approved by the owner on 2026-12-08, none of it was called from anywhere:
  `listRecords`, `listLeads`, `listCourseEntries` in the admin API client; the two admin
  proxy routes only they used (`app/api/records/route.ts`, `app/api/leads/route.ts`); a
  second `return` that could never run in `crm_client.py`.
- No dependency, feature or data was deleted.

## Kept

- The `PilImage` import in `ocr.py` was listed as unused by mistake: a type annotation uses it.
- The backend endpoints behind the removed calls: other systems may use them.

## Not done

| Item | Why |
|---|---|
| Split files over 500 lines (19, not counting data) | Not started. Four of them are changed or removed by the intake branch, so those wait for its merge. The others are plain cleanup with no speed effect. |
| Alumni multi-file upload and add-documents in the background | Still run inside the request. The ZIP upload already runs in the background. Needs a screen change, so it is its own piece of work. |
| Load test on the server, with more web workers | Needs the server. Set `WEB_CONCURRENCY` one step at a time. |
| 1000 searches at the same moment | Not reached: one process answered 379 of 1000. Gemini's limit (about 168 calls a minute with 12 free keys) is the lower ceiling; going beyond it needs a paid Gemini plan. |
| Server-side rendering of admin pages | The pages are browser-rendered and sign-in is browser-side; changing that is a redesign. Lists are already paged and searched on the server. |
| Course Entries first page | The intake branch removes that page. |
| Data reset and migration (Phase 6) | The owner's decision. Nothing was deleted or migrated. |
