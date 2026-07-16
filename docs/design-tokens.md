# ShabujGlobal Design Tokens
## Canonical source — "Editorial Global Academia," not generic SaaS

Luxury doesn't mean more decoration — it means restraint, precision, and one memorable signature.
Use these tokens directly. Don't invent new colors/fonts ad hoc.

## Color

| Token | Value | Use |
|---|---|---|
| Ink (text) | `#1C2321` | Primary text |
| Paper (background) | `#FAFAF8` | Page background |
| Primary (deep emerald) | `#143C2B` | Headlines, primary actions |
| Brand accent (brighter green) | `#1B5E20` | Active states, links |
| Premium accent (muted brass) | `#A6824A` | Sparing use only — dividers, active underlines |
| Status — live/scraped/active | `#1B5E20` on `#E8F5E9` | Green badge |
| Status — staging/pending/superseded | `#B7791F` on `#FFF3DC` | Amber badge |
| Status — flagged/removed/orphaned/error | `#9B4A3F` on `#FBEAE7` | Red badge |

## Typography

| Role | Font | Notes |
|---|---|---|
| Display/headlines | Fraunces | Serif, editorial. Large sizes only. |
| Body/UI | Inter | Clean grotesk. All interface text, all admin-panel data. |
| Data/IDs | IBM Plex Mono | Chunk IDs, alumni IDs, anything code-like in the admin panel. |

## Layout

- Spacing scale: 4px base unit — 4 / 8 / 12 / 16 / 24 / 32 / 48 / 64
- Corner radius: 12px for cards, 8px for buttons/inputs — soft but not bubbly
- Borders over shadows: 1px hairline in a low-contrast tone for definition. Reserve shadow for one elevated moment (e.g. a modal), not every card.
- One signature motion: a quiet reveal on the student widget's final recommendation card. No hover animation elsewhere — restraint is the point.

## Two Surfaces, One Language

- **Student widget**: generous whitespace, serif headlines, aspirational tone — this is the "moment" of the product.
- **Admin panel**: same palette and type, smaller scale, higher density, table/card hybrids. Status colors above are used consistently everywhere a status appears — never a one-off color for a status badge.

Build a shared `tokens.ts` / Tailwind theme config from this once, and reference it everywhere. Never hardcode a hex value in a component.