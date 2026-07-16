/**
 * Shared design tokens — the TypeScript mirror of docs/design-tokens.md
 * ("Editorial Global Academia"). The Tailwind side lives in
 * src/app/globals.css (@theme); both must stay in sync with the doc.
 * Never hardcode a hex value in a component — reference these.
 */

export const colors = {
  ink: "#1C2321", // primary text
  paper: "#FAFAF8", // page background
  primary: "#143C2B", // deep emerald — headlines, primary actions
  brand: "#1B5E20", // brighter green — active states, links
  brass: "#A6824A", // premium accent — sparing: dividers, active underlines
  status: {
    green: { text: "#1B5E20", bg: "#E8F5E9" }, // live / scraped / active
    amber: { text: "#B7791F", bg: "#FFF3DC" }, // staging / pending / superseded
    red: { text: "#9B4A3F", bg: "#FBEAE7" }, // flagged / removed / orphaned / error
  },
} as const;

export const fonts = {
  display: "Fraunces", // serif, editorial — large sizes only
  body: "Inter", // all interface text and admin-panel data
  mono: "IBM Plex Mono", // chunk ids, alumni ids, anything code-like
} as const;

/** 4px base unit; the only steps the spec allows. */
export const spacingScale = [4, 8, 12, 16, 24, 32, 48, 64] as const;

export const radius = {
  card: 12, // soft but not bubbly
  control: 8, // buttons, inputs, badges
} as const;
