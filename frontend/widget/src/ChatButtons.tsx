export function SendButton({ label = "Send" }: { label?: string }) {
  return (
    <button
      type="submit"
      class="tw:flex tw:shrink-0 tw:items-center tw:gap-[7px] tw:whitespace-nowrap tw:rounded-lg tw:bg-widget-navy-deep tw:px-[17px] tw:h-10 tw:text-[13px] tw:font-semibold tw:text-white tw:outline-none tw:hover:bg-widget-primary tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary"
    >
      {label}
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" class="tw:h-[14px] tw:w-[14px]" aria-hidden="true"><path d="M5 12h14" stroke-linecap="round" stroke-linejoin="round" /><path d="m13 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" /></svg>
    </button>
  );
}

export function SkipButton({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      class="tw:flex tw:shrink-0 tw:items-center tw:gap-1 tw:whitespace-nowrap tw:rounded-lg tw:border tw:border-dashed tw:border-[#D3D9E5] tw:bg-widget-surface tw:h-10 tw:px-[14px] tw:text-[12.5px] tw:font-semibold tw:text-widget-ink-faint tw:outline-none tw:hover:bg-[#F1F3F8] tw:hover:text-widget-ink tw:hover:border-[#B9C2D2]"
    >
      Skip
    </button>
  );
}
