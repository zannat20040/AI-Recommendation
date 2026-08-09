export function BotAvatar() {
  return (
    <span class="tw:flex tw:h-[26px] tw:w-[26px] tw:shrink-0 tw:items-center tw:justify-center tw:rounded-full tw:bg-[#EEF2FB] tw:text-[11px] tw:font-bold tw:text-widget-primary">
      S
    </span>
  );
}

export function TypingIndicator() {
  return (
    <div class="tw:flex tw:items-end tw:gap-[9px]">
      <BotAvatar />
      <div class="tw:flex tw:gap-[5px] tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-[13px]">
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:150ms]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-[#8A93A3] tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:300ms]" />
      </div>
    </div>
  );
}
