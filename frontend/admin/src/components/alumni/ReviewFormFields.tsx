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

export function LabeledSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[11px] font-semibold text-ink-muted">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full h-9 px-2 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none cursor-pointer box-border focus:border-primary focus:shadow-focus-ring"
      >
        <option value="">Select a university</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </label>
  );
}
