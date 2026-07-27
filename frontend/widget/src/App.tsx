import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { ChatFlow } from "./ChatFlow";
import { UploadFlow } from "./UploadFlow";

type Mode = "choose" | "chat" | "upload";

function ChatIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-5 tw:w-5" aria-hidden="true">
      <path
        d="M4 12a8 8 0 1 1 3.2 6.4L4 20l1.4-3.6A7.96 7.96 0 0 1 4 12Z"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
  );
}

function UploadIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-5 tw:w-5" aria-hidden="true">
      <path d="M12 15V4M8 8l4-4 4 4" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function ArrowIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" class="tw:h-3 tw:w-3" aria-hidden="true">
      <path d="M3.5 8h9M8.5 4l4 4-4 4" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

function ChoiceCard({
  icon,
  iconBg,
  iconColor,
  gradientTint,
  borderColor,
  hoverBorderColor,
  shadowColor,
  title,
  description,
  ctaLabel,
  ctaColor,
  onClick,
}: {
  icon: ComponentChildren;
  iconBg: string;
  iconColor: string;
  gradientTint: string;
  borderColor: string;
  hoverBorderColor: string;
  shadowColor: string;
  title: string;
  description: string;
  ctaLabel: string;
  ctaColor: string;
  onClick: () => void;
}) {
  const [hover, setHover] = useState(false);
  return (
    <button
      type="button"
      onClick={onClick}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        backgroundImage: `linear-gradient(160deg, ${gradientTint}, rgba(40,42,66,0.9))`,
        borderColor: hover ? hoverBorderColor : borderColor,
        transform: hover ? "translateY(-3px)" : "translateY(0)",
        boxShadow: hover ? `0 16px 32px -16px ${shadowColor}` : "none",
      }}
      class="tw:flex tw:flex-1 tw:flex-col tw:items-start tw:gap-4 tw:overflow-hidden tw:rounded-[20px] tw:border tw:px-6 tw:py-7 tw:text-left tw:outline-none tw:transition-all tw:duration-200 tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary tw:focus-visible:ring-offset-2 tw:focus-visible:ring-offset-widget-surface"
    >
      <span
        style={{ background: iconBg, color: iconColor, boxShadow: `0 8px 18px -6px ${shadowColor}` }}
        class="tw:flex tw:h-12 tw:w-12 tw:items-center tw:justify-center tw:rounded-[14px]"
      >
        {icon}
      </span>
      <span class="tw:block">
        <span class="tw:block tw:font-outfit tw:text-base tw:font-bold tw:text-white">{title}</span>
        <span class="tw:mt-1.5 tw:block tw:text-[12.5px] tw:font-medium tw:leading-[1.5] tw:text-white/50">
          {description}
        </span>
      </span>
      <span
        style={{ color: ctaColor }}
        class="tw:mt-0.5 tw:flex tw:items-center tw:gap-1.5 tw:text-xs tw:font-bold"
      >
        {ctaLabel}
        <ArrowIcon />
      </span>
    </button>
  );
}

function Landing({ onChat, onUpload }: { onChat: () => void; onUpload: () => void }) {
  return (
    <div>
      <div class="tw:relative tw:mb-10 tw:text-center">
        <div
          aria-hidden="true"
          style={{ background: "radial-gradient(circle, rgba(105,108,255,0.28), transparent 70%)" }}
          class="tw:pointer-events-none tw:absolute tw:-top-15 tw:left-1/2 tw:h-70 tw:w-70 tw:-translate-x-1/2 tw:rounded-full tw:blur-[6px]"
        />
        <span class="tw:relative tw:mb-5.5 tw:inline-flex tw:items-center tw:gap-1.5 tw:rounded-full tw:border tw:border-widget-brand/30 tw:bg-widget-brand/12 tw:px-3.5 tw:py-1.5">
          <span class="tw:h-1.5 tw:w-1.5 tw:rounded-full tw:bg-widget-brand" />
          <span class="tw:text-[11.5px] tw:font-bold tw:tracking-wide tw:text-widget-brand-tint">
            Free · takes about 5 minutes
          </span>
        </span>
        <h1
          class="tw:relative tw:font-outfit tw:text-[32px] tw:font-extrabold tw:leading-[1.25] tw:tracking-[-0.6px] tw:text-white"
        >
          Let&apos;s find universities
          <br />
          that fit <span class="tw:text-widget-primary-tint">you</span>.
        </h1>
        <p class="tw:relative tw:mt-3 tw:text-[14.5px] tw:font-medium tw:text-white/50">
          Chat with us, or upload your documents and we&apos;ll do the rest.
        </p>
      </div>

      <div class="tw:grid tw:grid-cols-2 tw:gap-4.5">
        <ChoiceCard
          icon={<ChatIcon />}
          iconBg="#696CFF"
          iconColor="#fff"
          gradientTint="rgba(105,108,255,0.14)"
          borderColor="rgba(105,108,255,0.3)"
          hoverBorderColor="#696CFF"
          shadowColor="rgba(105,108,255,0.6)"
          title="Chat with us"
          description="Answer a few quick questions, at your own pace."
          ctaLabel="Start chatting"
          ctaColor="#a5a7ff"
          onClick={onChat}
        />
        <ChoiceCard
          icon={<UploadIcon />}
          iconBg="#00CFE8"
          iconColor="#0c2a2e"
          gradientTint="rgba(0,207,232,0.14)"
          borderColor="rgba(0,207,232,0.3)"
          hoverBorderColor="#00CFE8"
          shadowColor="rgba(0,207,232,0.5)"
          title="Upload your documents"
          description="We'll pull your details out automatically."
          ctaLabel="Start uploading"
          ctaColor="#5be3f2"
          onClick={onUpload}
        />
      </div>
    </div>
  );
}

export function App() {
  const [mode, setMode] = useState<Mode>("choose");
  const goLanding = () => setMode("choose");

  return (
    // Reference is a full dark page, not just a dark card floating on
    // whatever background the host happens to have (min-height:100vh,
    // background:#1E1E2D, centered, padding:40px 20px) -- this is the
    // widget's own "moment," not a small corner bubble, so it owns the
    // full-bleed backdrop. color-scheme:dark is scoped to this root only
    // (not the host page) so native controls (select popups, checkboxes,
    // scrollbars) render with dark chrome instead of the browser default
    // light one. h-dvh (not h-screen/100vh) tracks the browser's actual
    // visible viewport as mobile address/toolbars show or hide, instead of
    // the static 100vh that can run taller than what's really visible.
    <div
      style={{ colorScheme: "dark" }}
      class="tw:flex tw:h-dvh tw:flex-col tw:bg-widget-paper tw:px-5 tw:py-10"
    >
      {/* h-screen (not min-h-screen) + flex-1 below -- the chat/upload card
          must always occupy the full available height, not shrink-wrap its
          content and float in a sea of empty backdrop on a short
          conversation. Landing has no card border in the reference either,
          so it just centers its (naturally short) content instead of
          stretching. */}
      <div class="tw:mx-auto tw:flex tw:min-h-0 tw:w-full tw:max-w-150 tw:flex-1 tw:flex-col tw:font-jakarta">
        {mode === "choose" && (
          <div class="tw:flex tw:flex-1 tw:items-center tw:justify-center tw:overflow-y-auto">
            <div class="tw:w-full">
              <Landing onChat={() => setMode("chat")} onUpload={() => setMode("upload")} />
            </div>
          </div>
        )}
        {mode === "chat" && <ChatFlow onBack={goLanding} />}
        {mode === "upload" && <UploadFlow onBack={goLanding} />}
      </div>
    </div>
  );
}
