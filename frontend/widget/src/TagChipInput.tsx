import { useRef, useState } from "preact/hooks";

function XIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-3 tw:w-3" aria-hidden="true">
      <path d="m4 4 8 8M12 4l-8 8" stroke-linecap="round" />
    </svg>
  );
}

// Accessible chip/tag input: type + Enter commits a validated chip; the text
// input is the only regular Tab stop (native multi-select is also one tab
// stop), existing chips are reached from it via ArrowLeft and navigated/
// removed with arrow keys + Backspace/Delete -- never a separate Tab stop
// each, matching how a native control keeps arrow-key navigation internal.
export function TagChipInput({
  chips,
  onAdd,
  onRemove,
  placeholder,
  ariaLabel,
}: {
  chips: string[];
  onAdd: (rawToken: string) => void;
  onRemove: (index: number) => void;
  placeholder: string;
  ariaLabel: string;
}) {
  const [draft, setDraft] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const chipRefs = useRef<(HTMLButtonElement | null)[]>([]);

  function commitDraft() {
    const trimmed = draft.trim();
    if (!trimmed) return;
    onAdd(trimmed);
    setDraft("");
  }

  function focusChip(index: number) {
    chipRefs.current[index]?.focus();
  }

  function handleInputKeyDown(event: KeyboardEvent) {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      commitDraft();
    } else if (event.key === "Backspace" && draft === "" && chips.length > 0) {
      event.preventDefault();
      onRemove(chips.length - 1);
    } else if (event.key === "ArrowLeft" && draft === "" && chips.length > 0) {
      event.preventDefault();
      focusChip(chips.length - 1);
    }
  }

  function handleChipKeyDown(event: KeyboardEvent, index: number) {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      if (index > 0) focusChip(index - 1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      if (index < chips.length - 1) focusChip(index + 1);
      else inputRef.current?.focus();
    } else if (event.key === "Backspace" || event.key === "Delete") {
      event.preventDefault();
      onRemove(index);
      if (index > 0) focusChip(index - 1);
      else inputRef.current?.focus();
    }
  }

  return (
    <div class="tw:min-w-0 tw:flex-1 tw:flex tw:flex-wrap tw:items-center tw:gap-1.5 tw:rounded-xl tw:border tw:border-white/10 tw:bg-widget-paper tw:p-2 tw:focus-within:ring-2 tw:focus-within:ring-widget-primary">
      {chips.map((chip, i) => (
        <span
          key={`${chip}-${i}`}
          class="tw:inline-flex tw:items-center tw:gap-1 tw:rounded-full tw:bg-widget-primary/10 tw:py-1 tw:pl-2.5 tw:pr-1.5 tw:text-sm tw:text-widget-ink"
        >
          {chip}
          <button
            ref={(el) => {
              chipRefs.current[i] = el;
            }}
            type="button"
            aria-label={`Remove ${chip}`}
            tabIndex={-1}
            onKeyDown={(e) => handleChipKeyDown(e, i)}
            onClick={() => onRemove(i)}
            class="tw:rounded-full tw:p-0.5 tw:text-widget-ink-muted tw:outline-none tw:hover:text-widget-primary tw:focus-visible:ring-2 tw:focus-visible:ring-widget-primary"
          >
            <XIcon />
          </button>
        </span>
      ))}
      <input
        ref={inputRef}
        value={draft}
        onInput={(e) => setDraft((e.target as HTMLInputElement).value)}
        onKeyDown={handleInputKeyDown}
        placeholder={chips.length === 0 ? placeholder : ""}
        aria-label={ariaLabel}
        class="tw:min-w-[100px] tw:flex-1 tw:border-none tw:bg-transparent tw:py-1 tw:text-sm tw:text-widget-ink tw:outline-none"
      />
    </div>
  );
}
