import type { ComponentChildren } from "preact";

function BackIcon() {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" class="tw:h-3.5 tw:w-3.5" aria-hidden="true">
      <path d="M12.5 15 7 10l5.5-5" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

// Shared shell for every non-landing screen (chat, upload's 5 phases) --
// same rounded dark card + header the reference uses for all of them, so
// this exists once instead of being redrawn per flow.
export function WidgetShell({
  onBack,
  children,
}: {
  onBack: () => void;
  children: ComponentChildren;
}) {
  return (
    <div class="tw:flex tw:min-h-0 tw:flex-1 tw:flex-col tw:overflow-hidden tw:rounded-[20px] tw:border tw:border-white/[0.06] tw:bg-widget-surface">
      <div class="tw:flex tw:shrink-0 tw:items-center tw:border-b tw:border-white/[0.06] tw:px-6 tw:py-4">
        <button
          type="button"
          onClick={onBack}
          class="tw:flex tw:items-center tw:gap-1.5 tw:bg-transparent tw:p-0 tw:text-[13px] tw:font-bold tw:text-widget-primary-tint tw:outline-none tw:hover:text-widget-primary-tint/80"
        >
          <BackIcon />
          Back
        </button>
      </div>
      {children}
    </div>
  );
}
