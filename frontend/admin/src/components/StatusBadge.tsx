import { TONE_CLASSES, toneFor, type Tone } from "@/lib/status";

/** The single way a status is rendered — tone comes from docs/design-tokens.md. */
export function StatusBadge({
  status,
  tone,
  children,
}: {
  status?: string;
  tone?: Tone;
  children?: React.ReactNode;
}) {
  const resolved = tone ?? toneFor(status ?? "");
  return (
    <span
      className={`inline-flex items-center rounded-badge border px-2 py-0.5 text-xs font-medium ${TONE_CLASSES[resolved]}`}
    >
      {children ?? status}
    </span>
  );
}

/** Count pill for chunk totals — same three tones, no ad hoc colors. */
export function CountPill({
  label,
  count,
  tone,
}: {
  label: string;
  count: number;
  tone: Tone;
}) {
  if (count === 0) return null;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-badge border px-2 py-0.5 text-xs ${TONE_CLASSES[tone]}`}
    >
      <span className="font-semibold">{count}</span> {label}
    </span>
  );
}
