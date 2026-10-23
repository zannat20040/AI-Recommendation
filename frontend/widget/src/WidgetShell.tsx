import type { ComponentChildren } from "preact";

function BackIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" class="tw:h-[13px] tw:w-[13px]" aria-hidden="true">
      <path d="m15 18-6-6 6-6" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

export function WidgetShell({
  onBack, title, subtitle, children,
}: {
  onBack: () => void; title?: string; subtitle?: string; children: ComponentChildren;
}) {
  return (
    <section aria-label={title || "ShabujGlobal AI counsellor"} class="tw:flex tw:min-h-0 tw:min-w-0 tw:flex-1 tw:flex-col tw:overflow-hidden tw:rounded-[14px] tw:border tw:border-widget-border tw:bg-widget-surface tw:animate-[rise_0.22s_cubic-bezier(0.16,1,0.3,1)]">
      <div class="tw:flex tw:shrink-0 tw:items-center tw:gap-3 tw:border-b tw:border-widget-border-subtle tw:bg-[#FBFCFE] tw:px-[18px] tw:py-[13px]">
        <button type="button" onClick={onBack}
          class="tw:inline-flex tw:items-center tw:gap-[6px] tw:h-7 tw:rounded-[7px] tw:border tw:border-widget-border tw:bg-widget-surface tw:px-[10px] tw:text-xs tw:font-semibold tw:text-widget-ink-nav tw:hover:bg-[#F1F3F8] tw:hover:text-widget-ink"
        >
          <BackIcon />Back
        </button>
        {(title || subtitle) && (
          <div class="tw:min-w-0 tw:flex-1">
            {title && <div class="tw:text-[13.5px] tw:font-semibold tw:text-[#0C1730] tw:truncate">{title}</div>}
            {subtitle && <div class="tw:mt-px tw:text-[11.5px] tw:text-[#8A93A3] tw:truncate">{subtitle}</div>}
          </div>
        )}
      </div>
      {children}
    </section>
  );
}
