import { useRef } from "preact/hooks";

export type PillOption = { value: string; label: string; dotColor?: string };

// Fallback cycle for options that don't specify their own dotColor (e.g. a
// generic "select" step) -- these three hex values are the exact ones the
// reference's own cgpa-scale example uses (primary/brand/primary-tint), not
// arbitrary picks.
const DEFAULT_DOT_COLORS = ["#696cff", "#00cfe8", "#a5a7ff"];

// Accessible replacement for a native <select>/radio-button-row: a single
// role="radiogroup" with roving tabindex, so Tab treats the whole group as
// ONE stop (like a closed native <select>) and Arrow keys move AND commit
// the selection immediately (matching how arrow keys on a native <select>
// change its value right away, not just move a preview highlight).
export function PillRadioGroup({
  options,
  ariaLabel,
  onSelect,
}: {
  options: PillOption[];
  ariaLabel: string;
  onSelect: (option: PillOption) => void;
}) {
  const btnRefs = useRef<(HTMLButtonElement | null)[]>([]);

  function handleKeyDown(event: KeyboardEvent, index: number) {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      event.preventDefault();
      const next = (index + 1) % options.length;
      btnRefs.current[next]?.focus();
      onSelect(options[next]);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      event.preventDefault();
      const prev = (index - 1 + options.length) % options.length;
      btnRefs.current[prev]?.focus();
      onSelect(options[prev]);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(options[index]);
    }
  }

  return (
    <div role="radiogroup" aria-label={ariaLabel} class="tw:flex tw:flex-wrap tw:gap-2.5">
      {options.map((opt, i) => (
        <button
          key={opt.value}
          ref={(el) => {
            btnRefs.current[i] = el;
          }}
          type="button"
          role="radio"
          aria-checked={false}
          // Nothing in this group is ever pre-selected when it mounts (each
          // question is a fresh component instance) -- only the first pill
          // needs to be a Tab stop; the rest are reached via arrow keys.
          tabIndex={i === 0 ? 0 : -1}
          onClick={() => onSelect(opt)}
          onKeyDown={(e) => handleKeyDown(e, i)}
          class="tw:flex tw:items-center tw:gap-2 tw:rounded-[24px] tw:border-[1.5px] tw:border-widget-primary/40 tw:bg-widget-surface tw:px-5.5 tw:py-2.75 tw:text-[13.5px] tw:font-bold tw:text-white tw:shadow-[0_2px_8px_-2px_rgba(0,0,0,0.3)] tw:outline-none tw:transition-all tw:hover:-translate-y-px tw:hover:border-widget-primary tw:hover:bg-widget-primary tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary tw:focus-visible:ring-offset-2"
        >
          <span
            aria-hidden="true"
            style={{ background: opt.dotColor ?? DEFAULT_DOT_COLORS[i % DEFAULT_DOT_COLORS.length] }}
            class="tw:h-1.75 tw:w-1.75 tw:shrink-0 tw:rounded-full"
          />
          {opt.label}
        </button>
      ))}
    </div>
  );
}
