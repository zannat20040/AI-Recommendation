# Plan: course general information, and the rest of the refactor

Written 2026-12-07. Nothing in part 1 is built yet.

## 1. General university pages (fees, accommodation, scholarship) and courses

### What happens today

On `main`:
- "Find more pages" shows at most 100 links. The admin picks them. A scrape reads only the
  picked pages and does not follow links inside them.
- Of 6399 course entries in the dev database, 3 have accommodation, 2 a scholarship, 3 a
  deposit and 3071 a tuition fee.

On `feature/intake-based-courses` (not merged):
- Sitemap discovery already labels every page: course, listing, fees, scholarship,
  accommodation, admissions, general, other.
- The admin screens only ever list the `course_detail` label. The other pages are stored in
  `discovered_url` but never shown and never added to the whitelist. The branch's own ADR
  (decision 8) says they should be offered as whitelist candidates. That part is missing.
- "Find more pages" is removed on that branch, so a general page has to be added by hand.
- Only pages whose address contains certain words are kept, at most 1500, ranked by how many
  of those words appear. On a large site, course pages can fill the list and push general
  pages out. This is read from the code, not measured on a real site.
- Accommodation and fees are read from a course only when the course page itself states them.

### Steps

| Step | Change | Changes what students see? | Size |
|---|---|---|---|
| 1 | Show the fees, scholarship, accommodation and admissions pages, grouped. Ticked ones go to the whitelist and are scraped the normal way. | Only through the new content | Small |
| 2 | Keep room in the 1500 for general pages, and say on screen when pages were cut. | No | Small |
| 3 | At search time, also look up fees, scholarship and accommodation, as is already done for intake and career. | Yes | Small |
| 4 | One "common information" record per university, filled by AI from those pages and approved by a person. Used for every course; a course's own value wins. Attached when read, not copied into each course. | Yes | Large (new table, extends `docs/schema.sql`) |

Recommended order: 1, 2, 3, then 4.

### Before building

Done (2026-12-09): `main` was merged into the intake branch, the branch was tested on a real
university and merged into `main`. The old Course Entries pages and API are gone, so the
"Split files" and "Course Entries first page" items below no longer concern them.

## 2. Rest of the refactor, most urgent first

| Item | Why | State |
|---|---|---|
| Deploy does not run | The GitHub workflow stops with "missing server host": its secrets are not set. Its own comment says the Dokploy webhook is broken. | Needs the owner |
| Tests and lint before deploy | Phase 4 | Done on `chore/phase4-ci`, not merged |
| One Gemini limit for all processes | Phase 5, needed before more workers | Done on `perf/phase5-shared-gemini-limit`, not merged |
| Lock dependency versions | There is no lock file, so each build takes the newest releases, including new major versions | Next |
| Size limits on pages, uploads, requests, results | Phase 5 | To do |
| Background jobs with progress, more workers one at a time, load test with fake data | Phase 5, needs the server's size | To do |
| Remove unused code | Phase 3 | Waiting for approval, list below |
| Split files over 500 lines | Phase 3 | After the intake decision, since that branch deletes several of them |
| Course Entries first page, server-side rendering | Phase 2 | After the intake decision: that page is deleted there |
| Data reset and migration | Phase 6 | Not to be done without the owner's decision |

### Removal list to approve

- `listRecords` and `listLeads` in `frontend/admin/src/lib/api/records.ts`
- `frontend/admin/src/app/api/records/route.ts` and `app/api/leads/route.ts`
- `listCourseEntries` in `frontend/admin/src/lib/api/courseEntries.ts`
- unreachable code after `return` in `backend/app/services/crm_client.py`
- the unused `PilImage` import in `backend/app/services/ocr.py`

### Upgrades

Small updates are available for most packages. These are new major versions and need the
owner's permission: Next.js 16, TypeScript 7, Zod 4, Vite 8, Preact 11, google-genai 3,
Pinecone 10, redis-py 8.
