import type { UniversitySummary } from "@/lib/api";

// Match the reference design's row badge treatment exactly:
// - Green "N live" pill (counting scraped/live chunks)
// - Teal "N staging" pill (awaiting cutover) -- restored 2026-08-06, see
//   below
// - Amber "N flagged" pill (only shown when flagged > 0)
// - Pink/red "N purge retry" pill -- restored 2026-08-06, see below
// - Source chips: "WEB N" (active URLs) and "PDF N" (active PDFs)
//
// staging/purge-retry were dropped from this row in the manual UI edit
// along with superseded/orphaned -- the user asked for these two back
// specifically (superseded/orphaned stay detail-page-only, a deliberate
// choice). Colors are the exact same values the detail page's own
// CHUNK_TILES already uses for these two states (universities/[id]/page.tsx)
// -- reused here, not reinvented, so the two pages can never show a
// different color for the same real status.
// pillClassName/dotClassName are literal Tailwind utility strings (not
// built from a template expression) so Tailwind's static class scanner
// picks them up even though they're only ever read dynamically at render
// time -- same technique INDEX_ACCENTS uses for the row index badge.
// Colors matching an existing design token (docs/design-tokens.md) use that
// token; the rest (no exact token defined) use an arbitrary-value class
// with the exact same hex/rgba this file always used.
function chunkCountItems(u: UniversitySummary) {
  const items: {
    count: number;
    label: string;
    isStatus: boolean;
    dotClassName: string;
    pillClassName: string;
  }[] = [];

  const liveCount = u.chunks.scraped;
  if (liveCount > 0) {
    items.push({
      count: liveCount,
      label: " live",
      isStatus: true,
      dotClassName: "bg-status-green-dot",
      pillClassName: "text-status-green bg-status-green-bg rounded-full py-0.75 px-2.25",
    });
  }

  if (u.chunks.staging > 0) {
    items.push({
      count: u.chunks.staging,
      label: " staging",
      isStatus: true,
      dotClassName: "bg-brand",
      pillClassName: "text-brand bg-brand/10 rounded-full py-0.75 px-2.25",
    });
  }

  if (u.chunks.flagged > 0) {
    items.push({
      count: u.chunks.flagged,
      label: " flagged",
      isStatus: true,
      dotClassName: "bg-health-amber",
      pillClassName: "text-status-amber bg-status-amber-bg rounded-full py-0.75 px-2.25",
    });
  }

  if (u.chunks.purge_failed > 0) {
    items.push({
      count: u.chunks.purge_failed,
      label: " purge retry",
      isStatus: true,
      dotClassName: "bg-[#DB2777]",
      pillClassName: "text-status-red bg-[rgba(219,39,119,0.10)] rounded-full py-0.75 px-2.25",
    });
  }

  if (u.active_urls > 0) {
    items.push({
      count: u.active_urls,
      label: "WEB ",
      isStatus: false, // chips render no dot -- see isStatusPill below
      dotClassName: "",
      pillClassName: "text-[#2563C9] bg-[rgba(37,99,201,0.10)] rounded px-1.5 py-0.75",
    });
  }

  if (u.active_pdfs > 0) {
    items.push({
      count: u.active_pdfs,
      label: "PDF ",
      isStatus: false,
      dotClassName: "",
      pillClassName: "text-[#DB2777] bg-[rgba(219,39,119,0.10)] rounded px-1.5 py-0.75",
    });
  }

  return items;
}

export function ContentSummary({ university: u }: { university: UniversitySummary }) {
  const items = chunkCountItems(u);
  if (items.length === 0) {
    // self-start: the parent row (UniversityRow.tsx) is a flex-col
    // container, whose default align-items: stretch otherwise expands this
    // single child to the row's full width -- the other branch below never
    // showed this because its own wrapping <div> absorbs the stretch
    // instead of the individual pills inside it.
    return (
      <span className="self-start inline-flex items-center gap-1.25 text-[11px] font-semibold whitespace-nowrap text-status-red bg-status-red/6 rounded-full py-0.75 px-2.25">
        No content yet
      </span>
    );
  }
  // Status pills (live/staging/flagged/purge-retry) carry a colored dot and
  // use the body font; source chips (WEB/PDF) don't have a dot and use mono
  // -- distinguished by isStatus, not by re-deriving it from the label text
  // (which only worked while there were exactly 2 status pills).
  return (
    <div className="flex flex-wrap items-center gap-1.75">
      {items.map((item) => (
        <span
          key={item.label}
          className={`inline-flex items-center gap-1.25 text-[11.5px] font-semibold whitespace-nowrap ${
            item.isStatus ? "font-sans" : "font-mono tracking-[0.04em]"
          } ${item.pillClassName}`}
        >
          {item.isStatus && <span className={`h-1.25 w-1.25 rounded-full ${item.dotClassName}`} />}
          {item.label === "WEB " || item.label === "PDF " ? (
            <>{item.label}{item.count}</>
          ) : (
            <>{item.count}{item.label}</>
          )}
        </span>
      ))}
    </div>
  );
}
