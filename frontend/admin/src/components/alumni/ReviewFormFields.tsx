import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { FieldSource } from "@/lib/api";

export function FieldSourceTag({ source }: { source: FieldSource | null }) {
  if (!source || source.sources.length === 0) return null;
  return (
    <span
      className={`inline-flex flex-wrap items-center gap-1 text-[10.5px] font-medium font-mono max-w-full ${
        // amber (conflicting) vs. design-tokens.md's --color-primary navy (agreeing)
        source.conflicting ? "text-status-amber" : "text-primary"
      }`}
    >
      {source.conflicting && <span className="h-1.25 w-1.25 rounded-full bg-health-amber flex-none" />}
      {source.sources.map((s, i) => (
        <span key={s.upload_id} className="[word-break:break-word]">{s.original_filename}{i < source.sources.length - 1 ? ", " : ""}</span>
      ))}
    </span>
  );
}

// The merge step resolves certain fields TOGETHER from the same source
// document(s) (see alumni_merge.py's _BUNDLE_FIELDS/_PAIRED_FIELDS) and
// deliberately gives them all the same field_sources entry -- without this
// wrapper, several differently-labeled fields showing identical reference
// tags reads as a bug rather than the intentional "resolved as one unit"
// design it actually is.
export function BundleGroup({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="col-span-full flex flex-col gap-2.5 p-3 border border-line rounded-badge bg-surface-subtle">
      <span className="text-[10.5px] font-bold tracking-[0.06em] uppercase text-ink-subtle">
        {label}
      </span>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-3">
        {children}
      </div>
    </div>
  );
}

export function Checkbox({
  checked,
  onChange,
  label,
  source,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  source?: FieldSource | null;
}) {
  return (
    <label className="flex flex-wrap items-center gap-2 min-w-0 cursor-pointer text-[13px] text-ink">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="h-4 w-4 accent-primary cursor-pointer flex-none" />
      {label}
      {source !== undefined && <FieldSourceTag source={source} />}
    </label>
  );
}

export function LabeledInput({
  label,
  value,
  onChange,
  source,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  source: FieldSource | null;
}) {
  return (
    <label className="flex flex-col gap-1 min-w-0">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
      />
      <FieldSourceTag source={source} />
    </label>
  );
}

export function LabeledNumber({
  label,
  value,
  onChange,
  source,
  step,
}: {
  label: string;
  value: number | null;
  onChange: (v: number | null) => void;
  source: FieldSource | null;
  step?: number;
}) {
  return (
    <label className="flex flex-col gap-1 min-w-0">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <input
        type="number"
        step={step}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
      />
      <FieldSourceTag source={source} />
    </label>
  );
}

// Type-to-filter combobox, not a plain <select> -- with 100+ universities a
// scrollable dropdown meant hunting through the whole list by eye every
// time. Selection is only committed by picking a suggestion (click or
// Enter); editing the text after a pick clears the committed value so a
// half-typed search can never be mistaken for a real selection.
export function LabeledSelect({
  label,
  value,
  onChange,
  options,
  placeholder = "Type a university name...",
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
  placeholder?: string;
}) {
  const selected = options.find((o) => o.value === value) ?? null;
  const [query, setQuery] = useState(selected?.label ?? "");
  const [open, setOpen] = useState(false);
  const [highlighted, setHighlighted] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  // Set right before this component calls onChange itself (pick, or the
  // typing-clears-the-stale-selection case below) so the sync effect can
  // tell "value changed because the parent re-rendered with new data" apart
  // from "value changed because we just told the parent to change it" --
  // without this, clearing the selection while typing a fresh search
  // immediately wiped the just-typed text back to empty, since the clear
  // itself re-ran the sync effect before the next keystroke landed.
  const selfInitiatedChange = useRef(false);

  // Keeps the visible text in sync when the selected value changes from
  // outside this component -- e.g. an existing outcome's university_id is
  // already set before the (async-loaded) university list arrives.
  useEffect(() => {
    if (selfInitiatedChange.current) {
      selfInitiatedChange.current = false;
      return;
    }
    setQuery(selected?.label ?? "");
  }, [selected?.label]);

  useEffect(() => {
    function onClickOutside(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
        setQuery(selected?.label ?? "");
      }
    }
    document.addEventListener("mousedown", onClickOutside);
    return () => document.removeEventListener("mousedown", onClickOutside);
  }, [selected?.label]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((o) => o.label.toLowerCase().includes(q));
  }, [query, options]);

  function pick(option: { value: string; label: string }) {
    selfInitiatedChange.current = true;
    onChange(option.value);
    setQuery(option.label);
    setOpen(false);
  }

  function handleInputChange(v: string) {
    setQuery(v);
    setOpen(true);
    setHighlighted(0);
    if (value) {
      selfInitiatedChange.current = true;
      onChange("");
    }
  }

  function handleKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      setOpen(true);
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setHighlighted((i) => Math.min(i + 1, filtered.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setHighlighted((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      if (open && filtered[highlighted]) {
        e.preventDefault();
        pick(filtered[highlighted]);
      }
    } else if (e.key === "Escape") {
      setOpen(false);
      setQuery(selected?.label ?? "");
    }
  }

  return (
    <div className="flex flex-col gap-1 relative" ref={rootRef}>
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <input
        type="text"
        value={query}
        placeholder={placeholder}
        onChange={(e) => handleInputChange(e.target.value)}
        onFocus={() => setOpen(true)}
        onKeyDown={handleKeyDown}
        className="w-full h-9 px-2.5 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none box-border focus:border-primary focus:shadow-focus-ring"
      />
      {open && (
        <div className="absolute top-full left-0 right-0 mt-1 z-20 max-h-56 overflow-auto rounded-[7px] border border-line bg-white shadow-md">
          {filtered.length === 0 ? (
            <div className="px-2.5 py-2 text-[12.5px] text-ink-muted">
              No universities match &quot;{query}&quot;
            </div>
          ) : (
            filtered.map((o, i) => (
              <button
                key={o.value}
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(o)}
                onMouseEnter={() => setHighlighted(i)}
                className={`block w-full text-left px-2.5 py-1.5 text-[13px] font-sans cursor-pointer ${
                  i === highlighted ? "bg-surface-subtle" : "bg-white"
                } ${o.value === value ? "font-semibold text-ink" : "font-normal text-ink"}`}
              >
                {o.label}
              </button>
            ))
          )}
        </div>
      )}
    </div>
  );
}
