import { useEffect, useRef, useState } from "preact/hooks";
import { PHONE_COUNTRIES, type PhoneCountry } from "./phoneCountries";

// Searchable "+880 Bangladesh"-style dropdown for the phone country code.
// Reuses TagChipInput's keyboard-navigation shape (arrow keys move focus
// within a closed set, Enter/Escape commit/dismiss) rather than a native
// <select> -- a native select can't type-to-filter 245 options usefully.
export function PhoneCountrySelect({
  value,
  onChange,
  hasError,
}: {
  value: string | null; // iso2, e.g. "BD"
  onChange: (country: PhoneCountry) => void;
  hasError?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [highlighted, setHighlighted] = useState(0);
  // Real bug (2026-08-02): the popover always opened DOWNWARD with no
  // regard for how much space actually existed below the trigger before
  // hitting WidgetShell's own (load-bearing, never-remove) overflow-hidden
  // boundary -- invisible whenever the trigger sits near the bottom of the
  // widget's fixed-height shell, which is exactly where it lives in the
  // chat flow's footer. Computed once at open-time against the viewport
  // (WidgetShell fills ~the full viewport via h-dvh, so this is a reliable
  // proxy for "space before hitting its clip boundary" without needing to
  // walk the DOM for the actual clipping ancestor) -- not re-measured on
  // scroll/resize while open, same "simple over exhaustive" scope as the
  // rest of this component (no portal, no collision-detection library).
  const [openUpward, setOpenUpward] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // Keep in sync with the popover's own max-h-[260px] + the 6px gap below.
  const POPOVER_HEIGHT_PX = 260 + 6;

  const selected = value ? PHONE_COUNTRIES.find((c) => c.iso2 === value) : undefined;

  const filtered = query.trim()
    ? PHONE_COUNTRIES.filter((c) => {
        const q = query.trim().toLowerCase();
        return c.name.toLowerCase().includes(q) || c.dialCode.includes(q.replace(/^\+/, ""));
      })
    : PHONE_COUNTRIES;

  useEffect(() => {
    if (!open) return;
    searchRef.current?.focus();
    setHighlighted(0);
    function handleOutside(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, [open]);

  function toggleOpen() {
    if (!open && buttonRef.current) {
      const rect = buttonRef.current.getBoundingClientRect();
      const spaceBelow = window.innerHeight - rect.bottom;
      setOpenUpward(spaceBelow < POPOVER_HEIGHT_PX);
    }
    setOpen((v) => !v);
  }

  function commit(country: PhoneCountry) {
    onChange(country);
    setOpen(false);
    setQuery("");
  }

  function handleKeyDown(event: KeyboardEvent) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlighted((i) => Math.min(i + 1, filtered.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlighted((i) => Math.max(i - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (filtered[highlighted]) commit(filtered[highlighted]);
    } else if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
    }
  }

  return (
    <div ref={containerRef} class="tw:relative tw:shrink-0">
      <button
        ref={buttonRef}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="Select country calling code"
        onClick={toggleOpen}
        class={`tw:flex tw:h-full tw:items-center tw:gap-1.5 tw:rounded-lg tw:border tw:bg-[#FBFCFE] tw:px-3 tw:h-10 tw:text-[13.5px] tw:font-semibold tw:text-widget-ink tw:outline-none ${
          hasError ? "tw:border-widget-error/50" : "tw:border-widget-border"
        }`}
      >
        {selected ? `+${selected.dialCode}` : "Code"}
        <svg viewBox="0 0 12 8" fill="none" class="tw:h-2 tw:w-2.5 tw:opacity-60" aria-hidden="true">
          <path d="M1 1.5 6 6l5-4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
      </button>

      {open && (
        <div
          class={`tw:absolute tw:left-0 tw:z-20 tw:flex tw:max-h-[260px] tw:w-[260px] tw:flex-col tw:overflow-hidden tw:rounded-xl tw:border tw:border-widget-border tw:bg-widget-surface tw:shadow-[0_12px_28px_-8px_rgba(12,23,48,0.18)] ${
            openUpward ? "tw:bottom-[calc(100%+6px)]" : "tw:top-[calc(100%+6px)]"
          }`}
        >
          <input
            ref={searchRef}
            value={query}
            onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
            onKeyDown={handleKeyDown}
            placeholder="Search country or code..."
            aria-label="Search country or calling code"
            role="combobox"
            aria-expanded={open}
            aria-controls="phone-country-listbox"
            aria-activedescendant={filtered[highlighted] ? `phone-option-${filtered[highlighted].iso2}` : undefined}
            class="tw:m-2 tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-3 tw:py-2 tw:text-[13px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <ul id="phone-country-listbox" role="listbox" class="tw:m-0 tw:min-h-0 tw:flex-1 tw:list-none tw:overflow-y-auto tw:px-1 tw:pb-1.5">
            {filtered.length === 0 && (
              <li class="tw:px-3 tw:py-2 tw:text-[12.5px] tw:text-widget-ink-muted">No matches</li>
            )}
            {filtered.map((c, i) => (
              <li key={c.iso2}>
                <button
                  type="button"
                  id={`phone-option-${c.iso2}`}
                  role="option"
                  aria-selected={c.iso2 === value}
                  onMouseEnter={() => setHighlighted(i)}
                  onClick={() => commit(c)}
                  class={`tw:flex tw:w-full tw:items-center tw:gap-2 tw:rounded-lg tw:px-2.5 tw:py-2 tw:text-left tw:text-[13px] tw:outline-none ${
                    i === highlighted ? "tw:bg-widget-primary tw:text-white" : "tw:text-widget-ink"
                  }`}
                >
                  <span class="tw:w-11 tw:shrink-0 tw:font-mono tw:text-widget-brand-tint">
                    +{c.dialCode}
                  </span>
                  <span class="tw:truncate">{c.name}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
