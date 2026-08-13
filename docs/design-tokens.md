# ShabujGlobal Design Tokens

## Two apps, two palettes (as of 2026-08-05)

The admin panel and the student widget **no longer share one palette** — a prior pass
("Indigo Nightshift") did share dark indigo/cyan tokens between both apps; this pass replaced
only the **admin panel's** tokens with a new light navy palette ("Genesis Navy"), redesigning its
login page, `/` route, and access-denied screen. The **widget was not touched this session** and
still runs the dark "Indigo Nightshift" palette exactly as before.

Use these tokens directly. Don't invent new colors/fonts ad hoc.

Real source of truth: `frontend/admin/src/app/globals.css`'s `@theme` block (`--color-*`) and
`frontend/widget/src/tailwind.css`'s `@theme` block (`--color-widget-*`) — each app defines its
own values under its own prefix, independently themeable. If this file and either stylesheet ever
disagree, the stylesheet is correct; update this file to match.

## Admin panel — "Genesis Navy" (light)

| Token | Value | Use |
|---|---|---|
| `--color-ink` | `#101b33` | Primary text |
| `--color-ink-strong` | `#0c1730` | Headings / display-emphasis text — darker than `--color-ink`, e.g. sidebar brand name, page H1, row/drawer titles |
| `--color-ink-muted` | `#6b7688` | Secondary text (body copy) |
| `--color-ink-subtle` | `#9aa3b2` | Uppercase section labels, breadcrumb inactive segment, muted mono ids |
| `--color-ink-faint` | `#7d8799` | Default icon stroke, secondary subtitle/role text |
| `--color-ink-nav` | `#4a5567` | Sidebar nav link text (inactive) |
| `--color-paper` | `#f6f7fb` | Page background |
| `--color-surface` | `#ffffff` | Card/shell background |
| `--color-surface-subtle` | `#fbfcfe` | Between paper and surface — nested panels, drawer footers |
| `--color-line` | `#e4e7ef` | Hairline borders |
| `--color-hover-subtle` | `#f1f3f8` | Hover background for nav items / icon buttons sitting on a white surface |
| `--shadow-focus-ring` | `0 0 0 3px rgba(23,53,110,.12)` | Focus treatment on every Button/Input/SearchBar/Select — a soft navy glow (from the component bundle's own `--focus-ring-shadow`), not Tailwind's default solid `ring-2` |
| `--color-ink-black` | `#0a0a0a` | Genesis component-bundle `--text-primary` — default text inside `Button`/`Input`/`Select` (distinct from page-level `--color-ink`) |
| `--color-ink-placeholder` | `#9c9c9c` | Genesis component-bundle `--text-muted`/`--border-strong` — placeholder text, muted icons (search/select chevron), hover border on inputs |
| `--color-primary-border` | `#d6deef` | Pale primary-tinted border — add-record card, row hover border, "Get latest data" button, sidebar nav count badge |
| `--color-navy-deep` | `#0f2450` | Deep navy — add-record banner background, row "Publish" button background |
| `--color-primary` | `#17356e` | Navy — headlines, primary actions, sidebar active state |
| `--color-primary-hover` | `#0e2450` | Darker navy — hover/pressed state on primary-filled controls (named `--color-primary-hover` in the Claude Design source itself) |
| `--color-primary-tint` | `#2b4c7e` | **Darker** navy — text/icons on a pale primary-tinted background (see note below) |
| `--color-brand` | `#0d9488` | Teal — active states, links, secondary accent |
| `--color-brand-tint` | `#0f766e` | **Darker** teal — text/icons on a pale brand-tinted background |
| `--color-status-red` | `#e11d48` | Flagged/removed/orphaned/error, general danger color |
| `--color-status-red-tint` | `#9f1239` | **Darker** red — text/icons on a pale red-tinted background |
| `--color-status-amber` | `#96620a` | Staging/pending/superseded status pills |
| `--color-health-amber` | `#f59e0b` | Brighter amber — `/` page's content-health accent. Deliberately separate from `--color-status-amber`, not a replacement |
| `--color-status-green` | `#0f7a5a` | Live/scraped/active status pill text+border — `/` page's per-university "N live" pill. Updated 2026-08-05 to the Claude Design reference's exact Genesis `--success-500` green (was `#15803d`); grep-confirmed as this token's only caller, so the change didn't ripple elsewhere |
| `--color-status-green-dot` | `#10b981` | Brighter green for the "live" pill's dot specifically — the reference uses two shades (muted text, vivid dot), same pattern as its amber "flagged" pill |

**The `-tint` tokens are darker than their base hue, not lighter** — the inverse of the widget's
dark-theme relationship below. Their job is foreground text/icons sitting on a pale, low-opacity
same-hue background (e.g. a success banner's message text on a `bg-brand/10` fill), which needs
more contrast against a *light* page than the base hue alone gives — the same reasoning that made
the dark theme's tints lighter than their base, for the opposite reason.

Corner radius: `--radius-card: 12px`, `--radius-badge: 10px`. No separate button-radius token.

## Student widget — "Indigo Nightshift" (dark, unchanged this pass)

| Token | Value | Use |
|---|---|---|
| `--color-widget-ink` | `#e4e4f0` | Primary text (light-on-dark) |
| `--color-widget-ink-muted` | `#e4e4f0` @ 55% | Secondary text |
| `--color-widget-paper` | `#1e1e2d` | Input fields, bot chat bubbles, nested dark surfaces |
| `--color-widget-surface` | `#282a42` | Card/shell background |
| `--color-widget-primary` | `#696cff` | Indigo — headlines, primary actions, user chat bubbles |
| `--color-widget-primary-tint` | `#a5a7ff` | **Lighter** indigo — text/icons on a tinted background |
| `--color-widget-brand` | `#00cfe8` | Cyan — active states, links, secondary accent (upload flow) |
| `--color-widget-brand-tint` | `#5be3f2` | **Lighter** cyan — text/icons on a tinted background |
| `--color-widget-error` | `#ff3e4d` | General danger color |
| `--color-widget-error-tint` | `#ff8890` | **Lighter** red — text/icons on a tinted background |
| `--color-widget-error-message` | `#ff9aa3` | Chat error-bubble text specifically |
| `--color-widget-conflict` | `#ffb43c` | "Sources disagree" conflict tag |

The admin panel's `--color-status-green`/`--color-status-green-dot` (above) cover live/scraped/
active status. The widget still has no equivalent — add a real `--color-widget-*` token here rather
than hardcoding a hex value if one's ever needed.

## Typography

| App | Display | Body/UI | Data/IDs |
|---|---|---|---|
| Admin panel | **DM Sans** (`--font-display`) | **DM Sans** (`--font-sans`) | **JetBrains Mono** (`--font-mono`) |
| Student widget | **Outfit** | **Plus Jakarta Sans** | — |

Admin panel note: `--font-display` and `--font-sans` both resolve to the same DM Sans family —
weight/size carry the distinction between a heading and body text, not a separate typeface. The
reference design's actual display face ("General Sans") isn't on Google Fonts; self-hosting a
third-party commercial face wasn't worth the complexity for this pass, so DM Sans covers both
roles. This redesign's own three surfaces (`/`, `/login`, `AccessDenied`) reach DM Sans/JetBrains
Mono entirely through Tailwind's `font-display`/`font-sans`/`font-mono` utility classes — zero
inline `style={{ fontFamily: ... }}` overrides on any of them.

**Every other admin page is unchanged and still uses Outfit** (`alumni`, `leads`, `records`,
`settings/user-management`, `universities/[id]`, `StudentProfileModal`) — each references `var(--font-outfit)`
directly via inline style, bypassing the token layer entirely, exactly as before this pass. Outfit
stays loaded in `layout.tsx` (not wired into any `--font-*` token) purely so those pages keep
working; removing it wouldn't error, it would just silently drop their heading font to a generic
sans-serif fallback. Untangling that inline-style pattern onto the token layer is a real follow-up,
not attempted here since it touches those pages' own markup, out of scope for this pass.

Widget note: Outfit/Plus Jakarta Sans are loaded dynamically at mount (`main.tsx`'s `loadFonts` —
the widget has no static `<head>` to put a `next/font`-style link in), unchanged this pass.

## Two Surfaces, Different Languages

- **Student widget**: dark, immersive, full-viewport intake flow. Embeds into arbitrary
  third-party host pages (Preflight intentionally omitted, styles scoped under
  `#shabujglobal-widget` — see `tailwind.css`'s own comments for why).
- **Admin panel**: light, dense, professional console — a persistent left sidebar (not a top bar;
  see `components/Sidebar.tsx`), card/table hybrids. Status colors above are used consistently
  everywhere a status appears — never a one-off color for a status badge.

These are now two deliberately different visual languages for two different audiences (internal
staff vs. a prospective student), not a shared one. Reference `globals.css` / `tailwind.css`
directly when in doubt — this file summarizes them, it does not replace them. Never hardcode a hex
value in a component.
