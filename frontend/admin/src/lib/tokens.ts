/**
 * Shared design tokens — the TypeScript mirror of docs/design-tokens.md
 * ("Indigo Nightshift"). The Tailwind side lives in src/app/globals.css
 * (@theme); both must stay in sync with the doc.
 * Never hardcode a hex value in a component — reference these.
 */

export const colors = {
  ink: "#1C2321", // primary text
  paper: "#1E1E2D", // page background
  primary: "#696CFF", // indigo — headlines, primary actions
  brand: "#00CFE8", // cyan — active states, links, secondary accent
  status: {
    green: { text: "#1B5E20", bg: "#E8F5E9" }, // live / scraped / active
    amber: { text: "#B7791F", bg: "#FFF3DC" }, // staging / pending / superseded
    red: { text: "#FF3E4D", bg: "#FBEAE7" }, // flagged / removed / orphaned / error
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
