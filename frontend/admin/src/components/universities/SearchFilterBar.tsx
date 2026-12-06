import type { RefObject } from "react";
import { IconSearch, IconChevronDown } from "@/components/icons";

export function SearchFilterBar({
  search,
  onSearchChange,
  searchInputRef,
  countryFilter,
  onCountryFilterChange,
  countryOptions,
  sort,
  onSortChange,
}: {
  search: string;
  onSearchChange: (value: string) => void;
  searchInputRef: RefObject<HTMLInputElement | null>;
  countryFilter: string;
  onCountryFilterChange: (value: string) => void;
  countryOptions: { value: string; label: string }[];
  sort:
    | "name"
    | "country"
    | "live"
    | "flagged"
    | "no_content"
    | "staged"
    | "needs_paste"
    | "missing_vectors";
  onSortChange: (
    value:
      | "name"
      | "country"
      | "live"
      | "flagged"
      | "no_content"
      | "staged"
      | "needs_paste"
      | "missing_vectors",
  ) => void;
}) {
  return (
    // Row 1: search alone, always full width. Row 2: country + sort, equal
    // 50/50 split from sm up; below sm there's no longer room for two
    // selects side by side without cramping either label, so they stack to
    // full width each instead (2026-10 real request).
    <div className="flex flex-col gap-3">
      {/* Exact gen-search (SearchBar) values from the component bundle:
          44px tall, 12px radius, 14px side padding, 12px internal gap.
          Kept as a relative/absolute layout (not the component's own flex
          row) since that's this project's existing input-with-adornments
          pattern -- the visual result is identical either way. */}
      <label className="relative block w-full">
        <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
        <input
          ref={searchInputRef}
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
          placeholder="Search by name or id…"
          aria-label="Search universities"
          className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-11 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
        />
        <kbd className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 rounded-sm border border-line bg-hover-subtle px-1.5 py-0.5 font-mono text-xs text-ink-placeholder">
          /
        </kbd>
      </label>

      <div className="flex flex-col gap-3 sm:flex-row">
        {/* Exact gen-select values: appearance:none + a custom absolutely-
            positioned chevron (14px, --text-muted), not the browser's own
            native arrow -- the reference wants one consistent chevron glyph
            across browsers, not each OS's default. */}
        <span className="relative block w-full sm:flex-1">
          <select
            value={countryFilter}
            onChange={(e) => onCountryFilterChange(e.target.value)}
            aria-label="Filter by country"
            className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          >
            <option value="">All countries</option>
            {countryOptions.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
          <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
        </span>
        <span className="relative block w-full sm:flex-1">
          <select
            value={sort}
            onChange={(e) => onSortChange(e.target.value as typeof sort)}
            aria-label="Sort or filter universities"
            className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          >
            <optgroup label="Sort">
              <option value="name">Sort: name (A–Z)</option>
              <option value="country">Sort: country</option>
              <option value="live">Sort: most live records</option>
              <option value="flagged">Sort: most flagged</option>
            </optgroup>
            {/* Real filters, not sorts -- hide everything that doesn't match,
                not just reorder (see page.tsx's filteredUniversities). */}
            <optgroup label="Show only">
              <option value="no_content">No content yet</option>
              <option value="staged">Staged, waiting to publish</option>
              <option value="needs_paste">Pages to paste</option>
              {/* chunks.orphaned: any chunk (staging/scraped/flagged) whose
                  Pinecone vector doesn't match Postgres right now -- broader
                  than the "needs sync retry" pill below (which only counts
                  the narrower, actually-actionable status='scraped' subset),
                  since this is meant as a plain "does this university have
                  any vector gap at all" visibility check, 2026-10 real
                  request. */}
              <option value="missing_vectors">Missing vectors</option>
            </optgroup>
          </select>
          <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
        </span>
      </div>
    </div>
  );
}
