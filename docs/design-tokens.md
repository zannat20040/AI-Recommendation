# ShabujGlobal Design Tokens
## Canonical source — "Indigo Nightshift"

Full dark indigo/cyan identity, shared exactly between the admin panel and the student widget.
Replaced the original light "Editorial Global Academia" palette (final decision 2026-07-27, after
the admin panel redesign) — that palette is no longer live anywhere and should not be reintroduced.
Use these tokens directly. Don't invent new colors/fonts ad hoc.

Real source of truth: `frontend/admin/src/app/globals.css`'s `@theme` block (`--color-*`) and
`frontend/widget/src/tailwind.css`'s `@theme` block (`--color-widget-*`) — both apps define the
same values under app-specific prefixes so each stays independently themeable. If this file and
either stylesheet ever disagree, the stylesheet is correct; update this file to match.

## Color

| Token (admin / widget) | Value | Use |
|---|---|---|
| `--color-ink` / `--color-widget-ink` | `#e4e4f0` | Primary text (light-on-dark) |
| `--color-ink-muted` / `--color-widget-ink-muted` | `#e4e4f0` @ 62% (admin) / 55% (widget) | Secondary text |
| `--color-paper` / `--color-widget-paper` | `#1e1e2d` | Page background (admin) / input fields, bot bubbles, nested surfaces (widget) |
| `--color-surface` / `--color-widget-surface` | `#282a42` | Card/shell background |
| `--color-primary` / `--color-widget-primary` | `#696cff` | Indigo — headlines, primary actions, CTAs, user chat bubbles |
| `--color-primary-tint` / `--color-widget-primary-tint` | `#a5a7ff` | Lighter indigo — text/icons on a tinted background |
| `--color-brand` / `--color-widget-brand` | `#00cfe8` | Cyan — active states, links, secondary accent (upload flow) |
| `--color-brand-tint` / `--color-widget-brand-tint` | `#5be3f2` | Lighter cyan — text/icons on a tinted background |
| `--color-status-red` / `--color-widget-error` | `#ff3e4d` | Flagged/removed/orphaned/error, general danger color |
| `--color-status-red-tint` / `--color-widget-error-tint` | `#ff8890` | Lighter red — text/icons on a tinted background |
| — / `--color-widget-error-message` | `#ff9aa3` | Widget-only: chat error-bubble text specifically |
| `--color-status-amber` | `#b7791f` | Staging/pending/superseded status pills (admin `/alumni`, `/universities/[id]`) |
| `--color-health-amber` / `--color-widget-conflict` | `#ffb43c` | Brighter amber — admin "/" content-health bar, widget "sources disagree" conflict tag. Deliberately a separate token from `--color-status-amber`, not a replacement. |

No live "green" status token currently exists in either app's `@theme` block (the admin panel's
earlier `--color-status-green*` tokens were removed as dead code in a pre-deployment cleanup pass —
if a live/scraped/active status color is needed again, add a real token here rather than
hardcoding a hex value).

## Typography

| Role | Font | Where it's actually applied |
|---|---|---|
| Headlines | **Outfit** | The real, live display font — every admin page (`/`, `/alumni`, `/universities/[id]`, `/leads`, `/records`) and `StudentProfileModal` set it via an inline `style={{ fontFamily: "var(--font-outfit), sans-serif" }}`, not a Tailwind utility class. The widget loads Outfit dynamically at mount (`main.tsx`'s `loadFonts` — the widget has no static `<head>` to put a `next/font`-style link in). |
| Body/UI (admin) | **Inter** | `globals.css`'s `body { font-family: var(--font-sans) }` — the real fallback for all non-headline admin text. |
| Body/UI (widget) | **Plus Jakarta Sans** | Loaded dynamically at mount alongside Outfit, matching the admin panel's pairing. |
| Data/IDs (admin only) | **IBM Plex Mono** | Chunk IDs, alumni IDs, and other code-like values — still real, used on `/`, `/alumni`, `/universities/[id]`, `/records`. |

`--font-display` (mapped to Fraunces) still exists in `globals.css` and a `font-display` utility
class is still applied alongside the inline Outfit style on several pages, but the inline style
always wins — Fraunces is not actually visible anywhere live. Left in place rather than removed in
this pass since untangling it touches real component markup, not just this doc (tracked in
`docs/roadmap.md` §9.10).

## Layout

- Corner radius: `--radius-card: 12px` (cards), `--radius-badge: 8px` (badges) — both real, defined in `globals.css`. No separate button-radius token currently exists.
- Borders over shadows: `--color-line` (ink at 12% opacity) is the real hairline border color; status badges use each status color at low opacity for their own border, same pattern.

## Two Surfaces, One Language

- **Student widget**: embeds into arbitrary third-party host pages (Preflight intentionally omitted, styles scoped under `#shabujglobal-widget` — see `tailwind.css`'s own comments for why).
- **Admin panel**: same palette and type pairing, denser layout, table/card hybrids. Status colors above are used consistently everywhere a status appears — never a one-off color for a status badge.

Reference `globals.css` / `tailwind.css` directly when in doubt — this file summarizes them, it
does not replace them. Never hardcode a hex value in a component.
