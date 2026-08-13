import { IconCheck, IconAlert, IconX } from "@/components/icons";
import type { ResultTier } from "@/lib/taskReports";

export function StatusBanner({
  banner,
  onDismiss,
}: {
  banner: { type: ResultTier; message: string } | null;
  onDismiss: () => void;
}) {
  if (!banner) return null;
  return (
    <div
      className={`flex items-center gap-3 rounded-2xl border px-4.5 py-3.5 ${
        banner.type === "success"
          ? "border-brand/30 bg-brand/10 text-brand-tint"
          : banner.type === "pending"
            ? "border-health-amber/30 bg-health-amber/10 text-health-amber"
            : "border-status-red/30 bg-status-red/10 text-status-red-tint"
      }`}
    >
      <span
        className={`flex h-6.5 w-6.5 shrink-0 items-center justify-center rounded-full ${
          banner.type === "success"
            ? "bg-brand/20"
            : banner.type === "pending"
              ? "bg-health-amber/20"
              : "bg-status-red/20"
        }`}
      >
        {banner.type === "success" ? (
          <IconCheck className="h-3.5 w-3.5" />
        ) : (
          <IconAlert className="h-3.5 w-3.5" />
        )}
      </span>
      <span className="text-sm font-semibold">{banner.message}</span>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="ml-auto flex h-6 w-6 shrink-0 items-center justify-center rounded-lg opacity-60 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-current"
      >
        <IconX className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}
