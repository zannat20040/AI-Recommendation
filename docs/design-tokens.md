# Design Tokens

Canonical design tokens for the admin panel and student widget. Referenced
from CLAUDE.md: **use these tokens, don't invent new colors/fonts ad hoc.**

> Provenance note: CLAUDE.md referenced this file before it existed in the
> repo; it was authored during Sprint 4 as a starting point. If a brand
> palette exists elsewhere, update the values here — the frontend reads them
> from one place (`frontend/admin/src/app/globals.css` mirrors this file).

## Status colors — the one non-negotiable rule

Everywhere a status appears (badge, table cell, count pill, toast, chart), it
uses exactly one of the three semantic tones below. Never introduce a fourth
tone and never recolor a status ad hoc.

| Tone | Meaning | Text/Icon | Background | Border |
|---|---|---|---|---|
| **green** | live / healthy | `#047857` | `#ECFDF5` | `#A7F3D0` |
| **amber** | pending / needs review | `#B45309` | `#FFFBEB` | `#FDE68A` |
| **red** | removed / error / attention | `#B91C1C` | `#FEF2F2` | `#FECACA` |

### Status → tone mapping (exhaustive)

| Status value | Where it appears | Tone |
|---|---|---|
| `scraped` (chunk) | live content | **green** |
| `active` (url / pdf / section / alumni) | source in the pipeline | **green** |
| `synced` (pinecone_status) | vector present | **green** |
| success / healthy / `ok` | reports, health | **green** |
| `staging` (chunk) | awaiting cutover | **amber** |
| unapplied metadata delta | awaiting review + cutover | **amber** |
| `superseded` (chunk view) | retired staging awaiting Purge | **amber** |
| task running / enqueued | scrape or cutover in flight | **amber** |
| `flagged` (chunk / alumni) | retired, awaiting Purge | **red** |
| `removed` (url / pdf / section) | flagged off, restorable | **red** |
| `orphaned` (pinecone_status) | row without a vector | **red** |
| `last_scrape_error`, failed delta check, any error | needs action | **red** |

## Brand & neutrals

| Token | Value | Use |
|---|---|---|
| `brand` | `#4F46E5` | primary buttons, links, focus rings |
| `brand-hover` | `#4338CA` | hover state |
| `ink` | `#0F172A` | headings, primary text |
| `ink-muted` | `#64748B` | secondary text, labels |
| `surface` | `#FFFFFF` | cards, tables |
| `surface-subtle` | `#F8FAFC` | page background, zebra rows |
| `line` | `#E2E8F0` | borders, dividers |

Destructive actions (Delete Entity, Purge) use the red tone's text color as
the button color — destructive ≠ a new color, it reuses the red status tone.

## Typography

- Font: system stack — `ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`
- Monospace (ids, URLs, JSON): `ui-monospace, "Cascadia Mono", Consolas, monospace`
- Sizes: 12px (badges/meta), 14px (body/tables), 16px (section titles), 20px (page titles). Weights: 400 body, 500 labels/buttons, 600 titles.

## Shape & spacing

- Radius: 6px (badges, buttons, inputs), 10px (cards, modals)
- Spacing scale: multiples of 4px; cards pad 16px; table cells 8px × 12px
- Focus: 2px ring in `brand` at 40% opacity; never remove focus outlines
