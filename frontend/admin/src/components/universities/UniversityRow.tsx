import Link from "next/link";
import type { UniversitySummary } from "@/lib/api";
import { IconRefresh, IconPublish, IconCleanUp, IconTrash } from "@/components/icons";
import { ContentSummary } from "./ContentSummary";

// Purely decorative row-position marker -- not tied to any real field, just
// the row's position in the current filtered list. Exact reference values:
// its mock-data generator's own `const ACCENTS = [...]`, cycled by
// `ACCENTS[i % ACCENTS.length]` as the badge's text color, with the same
// hex at 10% opacity as its background (`tintOf(accent, 0.1)`) -- not
// guessed, pulled straight from the reference's own script block.
// text/bg are literal Tailwind classes (not built from a template
// expression) precomputed once here -- the SAME hexToRgba(hex, 0.1) math
// this used to compute at render time via inline style, just baked into the
// source as a string so Tailwind's static scanner picks it up despite the
// color being chosen dynamically by index at render time.
const INDEX_ACCENTS = [
  { text: "text-[#2563c9]", bg: "bg-[rgba(37,99,201,0.1)]" },
  { text: "text-[#0d9488]", bg: "bg-[rgba(13,148,136,0.1)]" },
  { text: "text-[#7c3aed]", bg: "bg-[rgba(124,58,237,0.1)]" },
  { text: "text-[#db2777]", bg: "bg-[rgba(219,39,119,0.1)]" },
  { text: "text-[#c2810b]", bg: "bg-[rgba(194,129,11,0.1)]" },
  { text: "text-[#0e7490]", bg: "bg-[rgba(14,116,144,0.1)]" },
] as const;

export function UniversityRow({
  university: u,
  index,
  busy,
  busyAction,
  onRefreshData,
  onPublishUpdates,
  onCleanUp,
  onDelete,
}: {
  university: UniversitySummary;
  index: number;
  busy: boolean;
  busyAction: "scrape" | "cutover" | null;
  onRefreshData: () => void;
  onPublishUpdates: () => void;
  onCleanUp: () => void;
  onDelete: () => void;
}) {
  // Gates for the two zero-count states: no point letting staff hit an
  // action that has nothing to act on (a cutover with 0 staged chunks, a
  // purge with nothing flagged/superseded/orphaned/purge-failed) -- combined
  // with the existing busy gate, never replacing it.
  const nothingToPublish = u.chunks.staging === 0;
  const nothingToCleanUp =
    u.chunks.flagged + u.chunks.superseded + u.chunks.orphaned + u.chunks.purge_failed === 0;

  const accent = INDEX_ACCENTS[index % INDEX_ACCENTS.length];

  return (
    <li className="flex flex-wrap items-center gap-4 rounded-xl border border-line bg-surface px-4.5 py-3.75 transition duration-200 ease-[cubic-bezier(.16,1,.3,1)] hover:-translate-y-0.5 hover:border-primary-border hover:shadow-[0_8px_30px_rgba(12,23,48,0.08)]">
      <span
        aria-hidden="true"
        className={`flex h-9.5 w-9.5 shrink-0 items-center justify-center rounded-badge font-mono text-xs font-semibold ${accent.text} ${accent.bg}`}
      >
        {String(index + 1).padStart(2, "0")}
      </span>
      <div className="min-w-35 flex-[1_1_220px]">
        <Link
          href={`/universities/${u.master_university_id}`}
          className="rounded-sm font-display text-[15px] font-semibold tracking-[-0.015em] text-ink-strong outline-none hover:text-primary focus-visible:ring-2 focus-visible:ring-primary"
        >
          {u.university_name}
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-ink-muted">
          <span>{u.country ?? "Country not set"}</span>
          <span aria-hidden="true" className="text-[#d3d9e4]">
            /
          </span>
          <span className="font-mono text-[11.5px] text-ink-subtle">{u.master_university_id}</span>
        </div>
      </div>

      <div className="flex flex-col gap-1.5 min-w-35 flex-[1_1_230px]">
        <ContentSummary university={u} />
        {(u.course_count > 0 || u.pages_needing_paste > 0) && (
          <div className="flex flex-wrap items-center gap-1.75">
            {u.course_count > 0 && (
              <span className="inline-flex items-center rounded-full bg-brand/10 px-2.25 py-0.75 text-[11.5px] font-semibold text-brand">
                {u.course_count} course{u.course_count === 1 ? "" : "s"}
              </span>
            )}
            {u.intake_count > 0 && (
              <span className="inline-flex items-center rounded-full bg-brand/10 px-2.25 py-0.75 text-[11.5px] font-semibold text-brand">
                {u.intake_count} intake{u.intake_count === 1 ? "" : "s"}
              </span>
            )}
            {u.pages_needing_paste > 0 && (
              <span className="inline-flex items-center rounded-full bg-status-amber-bg px-2.25 py-0.75 text-[11.5px] font-semibold text-status-amber">
                {u.pages_needing_paste} to paste
              </span>
            )}
          </div>
        )}
        {u.delta_check_failed && (
          <span className="text-xs font-medium text-status-red">
            Couldn&apos;t check for updates last time
          </span>
        )}
        {!u.delta_check_failed && u.pending_field_count > 0 && (
          <span className="text-xs font-semibold text-health-amber">
            {u.pending_field_count} update{u.pending_field_count === 1 ? "" : "s"} ready for
            review
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <IconActionButton
          label="Get latest data"
          loadingLabel="Refreshing…"
          icon={<IconRefresh />}
          disabled={busy}
          loading={busyAction === "scrape"}
          onClick={onRefreshData}
          severity="info"
        />
        <IconActionButton
          label="Publish"
          loadingLabel="Publishing…"
          icon={<IconPublish />}
          disabled={busy || nothingToPublish}
          disabledReason={nothingToPublish ? "Nothing staged to publish" : undefined}
          loading={busyAction === "cutover"}
          onClick={onPublishUpdates}
          severity="primary"
        />
        <IconActionButton
          label="Clean up"
          icon={<IconCleanUp />}
          disabled={busy || nothingToCleanUp}
          disabledReason={nothingToCleanUp ? "Nothing to clean up" : undefined}
          onClick={onCleanUp}
          severity={nothingToCleanUp ? "neutral" : "caution"}
        />
        <SquareIconButton label="Delete" icon={<IconTrash />} disabled={busy} onClick={onDelete} />
      </div>
    </li>
  );
}

// Four distinct treatments, matching the design reference exactly -- these
// are not interchangeable severities, they read as four different kinds of
// action: "info" (Get latest data) is a routine, reversible background job;
// "primary" (Publish) is the main affirmative action so it's the one solid
// fill. Clean up is genuinely DYNAMIC in the reference's own script
// (`cleanBg`/`cleanBorder`/`cleanColor`, keyed off whether the row actually
// has anything flagged) -- "neutral" when there's nothing to clean up,
// "caution" (its exact amber values) only when there is. "destructive"
// (Delete) has no text treatment here since it renders as an icon-only
// square via SquareIconButton below.
const ACTION_BUTTON_CLASSES = {
  info: "border-primary-border bg-surface text-primary hover:bg-[#eef2fb] hover:border-[#b9c7e6] focus-visible:ring-primary",
  primary: "border-transparent bg-navy-deep text-white hover:bg-primary hover:shadow-[0_4px_12px_rgba(15,36,80,0.28)] focus-visible:ring-primary",
  neutral: "border-line bg-surface text-ink-nav hover:bg-hover-subtle focus-visible:ring-primary",
  caution: "border-[#f2d08a] bg-health-amber/12 text-status-amber hover:brightness-95 focus-visible:ring-health-amber",
} as const;

function IconActionButton({
  label,
  loadingLabel,
  icon,
  onClick,
  disabled,
  disabledReason,
  loading,
  severity,
}: {
  label: string;
  loadingLabel?: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  disabledReason?: string;
  loading?: boolean;
  severity: keyof typeof ACTION_BUTTON_CLASSES;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={loading ? (loadingLabel ?? label) : disabled && disabledReason ? disabledReason : label}
      className={`flex h-8 items-center gap-1.5 rounded-md border px-2.75 font-sans text-xs font-semibold outline-none transition disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${ACTION_BUTTON_CLASSES[severity]}`}
    >
      {loading ? (
        <span
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current"
        />
      ) : (
        icon
      )}
      <span className="hidden sm:inline">{loading ? (loadingLabel ?? label) : label}</span>
    </button>
  );
}

// Delete is the one truly irreversible action on this row -- the reference
// renders it as a fixed-size square icon button with no text label at any
// width, distinct from the other three (which always pair icon + label).
function SquareIconButton({
  label,
  icon,
  onClick,
  disabled,
}: {
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-status-red-line bg-surface text-status-red outline-none transition hover:bg-status-red/6 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-status-red focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
    >
      {icon}
    </button>
  );
}
