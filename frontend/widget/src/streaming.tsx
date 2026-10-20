import { useEffect, useRef, useState } from "preact/hooks";

// ── "Searching…" status ─────────────────────────────────────────────────
//
// POST /matching/search is one request/response -- the backend doesn't
// report which step it's on, so these labels are a time-based walk through
// the real order of the pipeline (filter -> evidence search -> AI writing),
// not a live progress feed. They exist so the wait reads as work in progress
// instead of a frozen line; the last label is deliberately honest about a
// slow run rather than pretending to a precise step.
const SEARCH_STAGES: { fromSecond: number; text: string }[] = [
  { fromSecond: 0, text: "Checking which universities fit your profile" },
  { fromSecond: 4, text: "Looking for similar students and past approvals" },
  { fromSecond: 9, text: "Comparing with university requirements" },
  { fromSecond: 15, text: "Writing your personalised recommendations" },
  { fromSecond: 30, text: "Still working on it, this one is taking a little longer" },
];

export function SearchProgress() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  const stage = [...SEARCH_STAGES].reverse().find((s) => seconds >= s.fromSecond) ?? SEARCH_STAGES[0];

  return (
    <div role="status" aria-live="polite" class="tw:mt-4 tw:flex tw:items-center tw:gap-2.5">
      <span class="tw:inline-block tw:h-[18px] tw:w-[18px] tw:shrink-0 tw:rounded-full tw:border-[2.5px] tw:border-widget-border tw:border-t-widget-brand tw:animate-[spin_0.9s_linear_infinite]" />
      {/* key restarts the fade each time the stage changes */}
      <span key={stage.text} class="widget-fade-in tw:font-semibold tw:text-widget-ink">
        <span class="widget-shimmer-text">{stage.text}</span>
        <span aria-hidden="true" class="tw:ml-0.5 tw:inline-flex tw:gap-[3px] tw:align-middle">
          <span class="widget-dot" />
          <span class="widget-dot tw:[animation-delay:150ms]" />
          <span class="widget-dot tw:[animation-delay:300ms]" />
        </span>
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
