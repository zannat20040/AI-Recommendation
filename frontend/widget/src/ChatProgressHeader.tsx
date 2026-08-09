export function ChatProgressHeader({ progress, label }: { progress: number; label: string }) {
  return (
    <div class="tw:flex tw:shrink-0 tw:items-center tw:gap-3 tw:px-[18px] tw:py-[12px] tw:border-b tw:border-widget-border-subtle">
      <div
        class="tw:h-[6px] tw:flex-1 tw:overflow-hidden tw:rounded-full tw:bg-widget-border-subtle"
        role="progressbar"
        aria-label="Progress through the questions"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(progress * 100)}
      >
        <div
          class="tw:h-full tw:rounded-full tw:bg-widget-primary tw:transition-[width] tw:duration-300"
          style={{ width: `${Math.max(progress * 100, 4)}%` }}
        />
      </div>
      <span class="tw:shrink-0 tw:text-[11.5px] tw:font-semibold tw:text-widget-ink-muted tw:whitespace-nowrap">
        {label}
      </span>
    </div>
  );
}
