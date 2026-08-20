// Client-only draft persistence for CourseEntryForm -- moving the form off
// a modal onto a standalone page doesn't, by itself, fix the "lost my
// unsaved edits" risk: a full tab reload/discard (e.g. the browser
// discarding a long-minimized tab under memory pressure) wipes ANY
// unpersisted React state equally, modal or page. This is the actual fix,
// same try/catch-safe localStorage shape as lib/uploadStatus.ts (never
// throws on a quota error or malformed JSON -- a lost draft is a bad UX
// moment, not a bug worth crashing the form over).

const STORAGE_KEY_PREFIX = "course_entry_draft:";

// "new" is the sentinel for the add-course form -- keyed separately from
// any real entry id so an in-progress add and an in-progress edit of an
// existing entry never collide, and two different existing entries' own
// drafts stay independent too.
export type CourseEntryDraftEntryId = number | "new";

function draftKey(universityId: string, entryId: CourseEntryDraftEntryId): string {
  return `${STORAGE_KEY_PREFIX}${universityId}:${entryId}`;
}

export type CourseEntryDraft<TForm> = {
  form: TForm;
  savedAt: number; // Date.now() at save time -- display-only ("4 minutes ago"), never compared against a server clock for correctness
};

export function saveDraft<TForm>(
  universityId: string,
  entryId: CourseEntryDraftEntryId,
  form: TForm,
): void {
  try {
    const draft: CourseEntryDraft<TForm> = { form, savedAt: Date.now() };
    window.localStorage.setItem(draftKey(universityId, entryId), JSON.stringify(draft));
  } catch {
    // localStorage full/unavailable -- the form still works, it just won't
    // survive a reload this time
  }
}

export function readDraft<TForm>(
  universityId: string,
  entryId: CourseEntryDraftEntryId,
): CourseEntryDraft<TForm> | null {
  try {
    const raw = window.localStorage.getItem(draftKey(universityId, entryId));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (
      parsed === null ||
      typeof parsed !== "object" ||
      !("form" in parsed) ||
      typeof parsed.savedAt !== "number"
    ) {
      return null;
    }
    return parsed as CourseEntryDraft<TForm>;
  } catch {
    return null;
  }
}

export function clearDraft(universityId: string, entryId: CourseEntryDraftEntryId): void {
  try {
    window.localStorage.removeItem(draftKey(universityId, entryId));
  } catch {
    // nothing to do if storage is unavailable -- there's nothing to clear
  }
}

// "4 minutes ago" -- display only, coarse enough that exact-second
// precision would be misleading (a draft is autosaved on a debounce, not
// on every keystroke).
export function formatRelativeTime(fromMs: number, nowMs: number): string {
  const diffSeconds = Math.max(0, Math.round((nowMs - fromMs) / 1000));
  if (diffSeconds < 60) return "just now";
  const diffMinutes = Math.round(diffSeconds / 60);
  if (diffMinutes < 60) return `${diffMinutes} minute${diffMinutes === 1 ? "" : "s"} ago`;
  const diffHours = Math.round(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours} hour${diffHours === 1 ? "" : "s"} ago`;
  const diffDays = Math.round(diffHours / 24);
  return `${diffDays} day${diffDays === 1 ? "" : "s"} ago`;
}
