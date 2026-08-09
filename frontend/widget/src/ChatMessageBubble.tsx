import { BotAvatar } from "./ChatAvatar";

export type Message = { from: "bot" | "user"; text: string; skipped?: boolean; isError?: boolean };

export function ChatMessageBubble({ message: m }: { message: Message }) {
  return (
    <div class={`tw:flex tw:flex-col tw:gap-1 ${m.from === "bot" ? "tw:items-start" : "tw:items-end"}`}>
      <div class="tw:flex tw:max-w-[86%] tw:items-end tw:gap-2">
        {m.from === "bot" && <BotAvatar />}
        <div
          class={
            m.from === "bot"
              ? m.isError
                ? "tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-widget-error-bg tw:border tw:border-widget-error/30 tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-widget-error-tint"
                : "tw:min-w-0 tw:rounded-[12px] tw:rounded-bl-[4px] tw:bg-[#F6F7FB] tw:border tw:border-widget-border-subtle tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-[#2B3B57]"
              : m.skipped
                ? "tw:min-w-0 tw:rounded-[12px] tw:rounded-br-[4px] tw:border tw:border-widget-border tw:bg-widget-surface tw:px-[14px] tw:py-2 tw:text-[12.5px] tw:font-semibold tw:italic tw:text-widget-ink-subtle"
                : "tw:min-w-0 tw:rounded-[12px] tw:rounded-br-[4px] tw:bg-widget-primary tw:px-[14px] tw:py-2.5 tw:text-[13.5px] tw:font-medium tw:leading-[1.55] tw:text-white"
          }
        >
          {m.text}
        </div>
      </div>
    </div>
  );
}
