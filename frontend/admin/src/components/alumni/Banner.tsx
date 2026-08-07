import { IconAlert, IconCheck, IconX } from "@/components/icons";

// Literal per-type Tailwind classes (not built from a template expression)
// so the static scanner picks them up despite `type` being chosen at
// render time -- all four colors per type are exact matches for an
// existing design token at the same opacity, confirmed against
// docs/design-tokens.md before mapping.
const BANNER_CLASSES = {
  success: { border: "border-brand/30", bg: "bg-brand/10", iconBg: "bg-brand/25", text: "text-brand-tint" },
  pending: { border: "border-health-amber/30", bg: "bg-health-amber/10", iconBg: "bg-health-amber/25", text: "text-status-amber" },
  error: { border: "border-status-red/30", bg: "bg-status-red/10", iconBg: "bg-status-red/25", text: "text-status-red-tint" },
} as const;

export function Banner({
  type,
  title,
  detail,
  onDismiss,
}: {
  type: "success" | "error" | "pending";
  title: string;
  detail?: string;
  onDismiss: () => void;
}) {
  const c = BANNER_CLASSES[type];
  return (
    <div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 ${c.border} ${c.bg}`}>
      <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${c.iconBg} ${c.text}`}>
        {type === "success" ? <IconCheck className="h-3.5 w-3.5" /> : type === "pending" ? <IconAlert className="h-3.5 w-3.5" /> : <IconX className="h-3.5 w-3.5" />}
      </span>
      <div className={`flex-1 ${c.text}`}>
        <p className="text-[13px] font-bold m-0">{title}</p>
        {detail && <p className="mt-0.75 text-[12px] font-medium opacity-85">{detail}</p>}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-transparent border-0 cursor-pointer opacity-60 hover:opacity-100"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}
