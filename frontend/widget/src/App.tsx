import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { ChatFlow } from "./ChatFlow";
import { UploadFlow } from "./UploadFlow";

type Mode = "choose" | "chat" | "upload";

function ChatIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" class="tw:h-[19px] tw:w-[19px]" aria-hidden="true">
      <path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function UploadIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" class="tw:h-[19px] tw:w-[19px]" aria-hidden="true">
      <path d="M12 15V3" stroke-linecap="round" stroke-linejoin="round" />
      <path d="m7 8 5-5 5 5" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function ArrowIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" class="tw:h-[13px] tw:w-[13px]" aria-hidden="true">
      <path d="M5 12h14" stroke-linecap="round" stroke-linejoin="round" />
      <path d="m13 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="#10B981" stroke-width="2.6" class="tw:h-3 tw:w-3" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function ChoiceCard({
  icon, iconBg, iconColor, title, description, ctaLabel, ctaColor, onClick,
}: {
  icon: ComponentChildren; iconBg: string; iconColor: string;
  title: string; description: string; ctaLabel: string; ctaColor: string;
  onClick: () => void;
}) {
  return (
    <button type="button" onClick={onClick}
      class="tw:flex tw:flex-col tw:gap-[14px] tw:rounded-[14px] tw:border tw:border-widget-border tw:bg-widget-surface tw:p-[22px] tw:text-left tw:font-jakarta tw:outline-none tw:transition-all tw:duration-[160ms] tw:hover:border-[#C0D0EC] tw:hover:-translate-y-0.5 tw:hover:shadow-[0_10px_26px_rgba(12,23,48,0.09)] tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary"
    >
      <span class="tw:flex tw:h-[42px] tw:w-[42px] tw:items-center tw:justify-center tw:rounded-[12px]" style={{ background: iconBg, color: iconColor }}>
        {icon}
      </span>
      <span class="tw:block">
        <span class="tw:block tw:text-base tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">{title}</span>
        <span class="tw:mt-[5px] tw:block tw:text-[13px] tw:leading-[1.55] tw:text-widget-ink-muted">{description}</span>
      </span>
      <span class="tw:inline-flex tw:items-center tw:gap-[6px] tw:text-[12.5px] tw:font-semibold" style={{ color: ctaColor }}>
        {ctaLabel} <ArrowIcon />
      </span>
    </button>
  );
}

function Landing({ onChat, onUpload }: { onChat: () => void; onUpload: () => void }) {
  return (
    <div class="tw:flex tw:flex-col tw:gap-[22px] tw:animate-[rise_0.22s_cubic-bezier(0.16,1,0.3,1)]">
      <div class="tw:text-center tw:px-1">
        <span class="tw:inline-flex tw:items-center tw:gap-[7px] tw:h-[26px] tw:px-3 tw:rounded-full tw:bg-[#EEF2FB] tw:border tw:border-[#D6DEEF] tw:text-[11.5px] tw:font-semibold tw:text-widget-primary">
          <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-widget-primary" />Free · about 5 minutes
        </span>
        <h1 class="tw:mt-[14px] tw:text-[clamp(28px,5vw,38px)] tw:font-bold tw:tracking-[-0.04em] tw:leading-[1.1] tw:text-[#0C1730] tw:text-pretty">Let's find universities<br/>that actually fit you.</h1>
        <p class="tw:mt-[10px] tw:mx-auto tw:max-w-[44ch] tw:text-[14.5px] tw:leading-[1.6] tw:text-widget-ink-muted tw:text-pretty">Tell us about yourself in a short chat, or drop in your documents and we'll read them for you.</p>
      </div>

      <div class="tw:grid tw:gap-[14px]" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))" }}>
        <ChoiceCard icon={<ChatIcon />} iconBg="#17356E" iconColor="#fff"
          title="Chat with us"
          description="A few quick questions, at your own pace. Skip anything you're unsure about."
          ctaLabel="Start chatting" ctaColor="#17356E" onClick={onChat}
        />
        <ChoiceCard icon={<UploadIcon />} iconBg="#ECF8F3" iconColor="#0F7A5A"
          title="Upload documents"
          description="Transcript, CV or IELTS report — we'll pull out your details automatically."
          ctaLabel="Start uploading" ctaColor="#0F7A5A" onClick={onUpload}
        />
      </div>

      <ul class="tw:flex tw:flex-wrap tw:justify-center tw:gap-2">
        {["No account needed", "242 partner universities", "Real counsellors, not bots"].map((label) => (
          <li key={label} class="tw:inline-flex tw:items-center tw:gap-[7px] tw:h-7 tw:px-3 tw:rounded-full tw:bg-widget-surface tw:border tw:border-widget-border tw:text-xs tw:text-[#5A6577]">
            <CheckIcon />{label}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function App() {
  const [mode, setMode] = useState<Mode>("choose");
  const goLanding = () => setMode("choose");

  return (
    <div
      // h-dvh (a fixed height), NOT min-h-dvh -- min-h-dvh has no upper
      // bound, so once chat content grew past one screen the WHOLE host
      // page scrolled instead of just the message list below (ChatFlow's
      // own overflow-y-auto region needs a genuinely bounded ancestor
      // height to have anything to scroll within; min-h-dvh never gives it
      // one, it just keeps growing).
      class="tw:flex tw:h-dvh tw:flex-col tw:items-center tw:px-5 tw:pb-14 tw:font-jakarta"
      style={{
        backgroundImage: "radial-gradient(#E1E6F2 1px, transparent 1px)",
        backgroundSize: "22px 22px",
        backgroundPosition: "0 -10px",
        backgroundColor: "#F6F7FB",
        paddingTop: "clamp(20px, 4vw, 44px)",
        colorScheme: "light",
      }}
    >
      {/* Brand header */}
      {mode === "choose" && (
        <header class="tw:mb-[clamp(20px,3vw,30px)] tw:flex tw:w-full tw:max-w-[680px] tw:items-center tw:gap-[11px]">
          <span class="tw:flex tw:h-8 tw:w-8 tw:shrink-0 tw:items-center tw:justify-center tw:rounded-[9px] tw:bg-widget-primary tw:text-[15px] tw:font-bold tw:tracking-[-0.02em] tw:text-white">S</span>
          <div class="tw:min-w-0">
            <div class="tw:text-[14.5px] tw:font-bold tw:tracking-[-0.02em] tw:text-[#0C1730]">ShabujGlobal</div>
            <div class="tw:mt-px tw:text-[11.5px] tw:text-widget-ink-faint">AI counsellor</div>
          </div>
          <div class="tw:ml-auto tw:flex tw:items-center tw:gap-[7px] tw:text-xs tw:text-widget-ink-muted">
            <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-widget-success-dot" />Counsellors online
          </div>
        </header>
      )}

      {/* Content area */}
      <div class="tw:flex tw:min-h-0 tw:flex-1 tw:w-full tw:max-w-[680px] tw:flex-col tw:gap-[18px]">
        {mode === "choose" && <Landing onChat={() => setMode("chat")} onUpload={() => setMode("upload")} />}
        {mode === "chat" && <ChatFlow onBack={goLanding} />}
        {mode === "upload" && <UploadFlow onBack={goLanding} />}
        <footer class="tw:text-center tw:text-[11.5px] tw:text-widget-ink-subtle">Your details stay private and are only shared with ShabujGlobal counsellors.</footer>
      </div>
    </div>
  );
}
