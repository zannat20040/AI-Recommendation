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
  const containerRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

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
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="Select country calling code"
        onClick={() => setOpen((v) => !v)}
        class={`tw:flex tw:h-full tw:items-center tw:gap-1.5 tw:rounded-xl tw:border tw:bg-widget-paper tw:px-3 tw:py-[13px] tw:text-[13.5px] tw:font-semibold tw:text-white tw:outline-none ${
          hasError ? "tw:border-widget-error/50" : "tw:border-white/10"
        }`}
      >
        {selected ? `+${selected.dialCode}` : "Code"}
        <svg viewBox="0 0 12 8" fill="none" class="tw:h-2 tw:w-2.5 tw:opacity-60" aria-hidden="true">
          <path d="M1 1.5 6 6l5-4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
      </button>

      {open && (
        <div class="tw:absolute tw:left-0 tw:top-[calc(100%+6px)] tw:z-20 tw:flex tw:max-h-[260px] tw:w-[260px] tw:flex-col tw:overflow-hidden tw:rounded-xl tw:border tw:border-white/10 tw:bg-widget-paper tw:shadow-[0_12px_28px_-8px_rgba(0,0,0,0.5)]">
          <input
            ref={searchRef}
            value={query}
            onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
            onKeyDown={handleKeyDown}
            placeholder="Search country or code..."
            aria-label="Search country or calling code"
            class="tw:m-2 tw:rounded-lg tw:border tw:border-white/10 tw:bg-widget-surface tw:px-3 tw:py-2 tw:text-[13px] tw:text-white tw:outline-none tw:focus-visible:border-widget-primary"
          />
          <ul role="listbox" class="tw:min-h-0 tw:flex-1 tw:overflow-y-auto tw:px-1 tw:pb-1.5">
            {filtered.length === 0 && (
              <li class="tw:px-3 tw:py-2 tw:text-[12.5px] tw:text-white/40">No matches</li>
            )}
            {filtered.map((c, i) => (
              <li key={c.iso2}>
                <button
                  type="button"
                  role="option"
                  aria-selected={c.iso2 === value}
                  onMouseEnter={() => setHighlighted(i)}
                  onClick={() => commit(c)}
                  class={`tw:flex tw:w-full tw:items-center tw:gap-2 tw:rounded-lg tw:px-2.5 tw:py-2 tw:text-left tw:text-[13px] tw:outline-none ${
                    i === highlighted ? "tw:bg-widget-primary/18 tw:text-white" : "tw:text-white/75"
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
