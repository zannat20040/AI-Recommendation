"use client";

import { toast } from "sonner";

// Persistent, explicit-choice confirmation for irreversible (or otherwise
// consequential) actions -- a Sonner toast that never auto-dismisses
// (duration: Infinity), requiring a deliberate Cancel/Confirm click instead
// of the native, unstyleable window.confirm(). Single shared implementation
// so this pattern doesn't drift across pages that each need it.
export function confirmAction({
  title,
  description,
  confirmLabel,
  destructive = true,
  onConfirm,
}: {
  title?: string;
  description: string;
  confirmLabel: string;
  destructive?: boolean;
  onConfirm: () => void;
}) {
  toast.custom(
    (id) => (
      <div className="flex w-80 flex-col gap-3 rounded-card border border-line bg-surface p-4 text-sm text-ink shadow-xl">
        {title && <p className="font-semibold">{title}</p>}
        <p>{description}</p>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => toast.dismiss(id)}
            className="rounded-badge border border-line px-3 py-1.5 text-xs font-medium text-ink outline-none hover:bg-surface-subtle focus-visible:ring-2 focus-visible:ring-primary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => {
              toast.dismiss(id);
              onConfirm();
            }}
            className={`rounded-badge px-3 py-1.5 text-xs font-medium text-white outline-none focus-visible:ring-2 ${
              destructive
                ? "bg-status-red hover:bg-status-red/90 focus-visible:ring-status-red"
                : "bg-primary hover:bg-primary/90 focus-visible:ring-primary"
            }`}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    ),
    { duration: Infinity },
  );
}
