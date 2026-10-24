import { useEffect, useRef, useState } from "preact/hooks";

// ── "Searching…" status ─────────────────────────────────────────────────
//
// The original waiting line, made visibly alive: a spinner beside the text
// with each letter rising and falling in a wave. Purely decorative -- the
// backend doesn't report progress, so nothing here claims a step.
const SEARCH_LABEL = "Finding your best-fit universities…";

export function SearchProgress() {
  return (
    <div role="status" aria-live="polite" class="tw:mt-4 tw:flex tw:items-center tw:gap-2.5">
      {/* Three green bouncing dots (2026-10 real request: a different
          animation + green), reusing the exact widget-typing-bounce
          keyframe TypingIndicator (ChatAvatar.tsx) already defines, just
          tw:bg-widget-brand (this project's established teal-green) instead
          of its gray -- consistent with the rest of the widget's own
          vocabulary rather than a one-off new animation/color. */}
      <span aria-hidden="true" class="tw:flex tw:shrink-0 tw:items-center tw:gap-1">
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-widget-brand tw:animate-[widget-typing-bounce_1.2s_infinite]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-widget-brand tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:150ms]" />
        <span class="tw:h-[6px] tw:w-[6px] tw:rounded-full tw:bg-widget-brand tw:animate-[widget-typing-bounce_1.2s_infinite] tw:[animation-delay:300ms]" />
      </span>
      <span class="tw:sr-only">{SEARCH_LABEL}</span>
      <span aria-hidden="true" class="tw:font-semibold tw:text-widget-ink">
        {[...SEARCH_LABEL].map((char, i) => (
          <span
            key={i}
            class="widget-wave-char"
            style={{ animationDelay: `${i * 55}ms`, whiteSpace: "pre" }}
          >
            {char}
          </span>
        ))}
      </span>
    </div>
  );
}

// ── Typewriter reveal ───────────────────────────────────────────────────
//
// The result arrives whole (the AI call is not streamed to the browser), so
// this reveals it progressively instead: one shared character counter walks
// through the segments in order. Pace is chosen so the whole answer takes
// about REVEAL_TARGET_SECONDS however long it is, never slower than
// MIN_CHARS_PER_SECOND, and "Show all" ends it at once.

const REVEAL_TARGET_SECONDS = 8;
const MIN_CHARS_PER_SECOND = 70;
const MAX_CHARS_PER_SECOND = 600;

// a result object that has already been revealed once is never retyped if
// its component remounts (e.g. the transcript re-rendering)
const revealedResults = new WeakSet<object>();

// stops the auto-follow below as soon as the student scrolls themselves
let userScrolled = false;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export interface Typewriter {
  // visible prefix of every segment, same order/length as the input
  visible: string[];
  // index of the segment currently being typed; -1 once everything is shown
  activeIndex: number;
  done: boolean;
  skip: () => void;
}

export function useTypewriter(segments: string[], key: object | null): Typewriter {
  const total = segments.reduce((n, s) => n + s.length, 0);
  const instant = key === null || revealedResults.has(key) || prefersReducedMotion();
  const [chars, setChars] = useState(instant ? total : 0);

  useEffect(() => {
    if (key === null) return;
    if (revealedResults.has(key) || prefersReducedMotion()) {
      revealedResults.add(key);
      setChars(total);
      return;
    }
    userScrolled = false;
    setChars(0);
    const charsPerSecond = Math.min(
      MAX_CHARS_PER_SECOND,
      Math.max(MIN_CHARS_PER_SECOND, total / REVEAL_TARGET_SECONDS),
    );
    let last = performance.now();
    let shown = 0;
    let frame = 0;
    const tick = (now: number) => {
      if (revealedResults.has(key)) {
        setChars(total);
        return;
      }
      shown += ((now - last) / 1000) * charsPerSecond;
      last = now;
      if (shown >= total) {
        revealedResults.add(key);
        setChars(total);
        return;
      }
      setChars(Math.floor(shown));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
    // total is derived from the same result the key identifies
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  let remaining = chars;
  let activeIndex = -1;
  const visible = segments.map((segment, i) => {
    const shownLength = Math.min(segment.length, remaining);
    remaining -= shownLength;
    if (activeIndex === -1 && shownLength < segment.length) activeIndex = i;
    return segment.slice(0, shownLength);
  });

  return {
    visible,
    activeIndex,
    done: activeIndex === -1,
    skip: () => {
      if (key !== null) revealedResults.add(key);
      setChars(total);
    },
  };
}

function Caret() {
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const stopFollowing = () => {
      userScrolled = true;
    };
    window.addEventListener("wheel", stopFollowing, { passive: true });
    window.addEventListener("touchmove", stopFollowing, { passive: true });
    // keeps the line being typed in view until the student scrolls themselves
    const follow = setInterval(() => {
      if (!userScrolled) ref.current?.scrollIntoView({ block: "nearest" });
    }, 200);
    return () => {
      window.removeEventListener("wheel", stopFollowing);
      window.removeEventListener("touchmove", stopFollowing);
      clearInterval(follow);
    };
  }, []);
  return <span ref={ref} aria-hidden="true" class="widget-caret" />;
}

// Screen readers get the full text once (not every partial character); sighted
// users get the typed prefix plus a blinking caret while it is being typed.
export function TypedText({
  full,
  visible,
  typing,
}: {
  full: string;
  visible: string;
  typing: boolean;
}) {
  return (
    <>
      <span class="tw:sr-only">{full}</span>
      <span aria-hidden="true">
        {visible}
        {typing && <Caret />}
      </span>
    </>
  );
}
