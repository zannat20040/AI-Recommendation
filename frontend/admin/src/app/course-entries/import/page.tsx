"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  api,
  type CommitStatus,
  type ImportGroup,
  type ImportMapping,
  type ImportSession,
  type IntakeOption,
  type MappingEntry,
  type SyncStatus,
  type UniversityOption,
  type ValidationReport,
} from "@/lib/api";
import { IconAlert, IconArrowLeft, IconCheck, IconRefresh, IconSearch } from "@/components/icons";
import { confirmAction } from "@/lib/confirmAction";

type Step = "sync" | "mapping" | "review" | "committing" | "done";

// Persisted across page reloads/tab closes -- the real pull (sync) and the
// real DB write (commit) both run as server-side background tasks now (see
// course_entry_import.py), so neither is actually lost if the browser goes
// away; this is only so the UI itself can find its way back to "still in
// progress, here's the live status" instead of forcing a restart from step
// one every time the admin reopens the tab.
const STORAGE_KEY = "course_import_active_run";

interface StoredRun {
  syncId?: string;
  sessionId?: string;
  committing?: boolean;
}

function loadStoredRun(): StoredRun | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw) as StoredRun) : null;
  } catch {
    return null;
  }
}

function saveStoredRun(run: StoredRun | null) {
  try {
    if (run) localStorage.setItem(STORAGE_KEY, JSON.stringify(run));
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // localStorage unavailable (private window, blocked) -- the page still
    // works, it just can't resume across a reload; not worth surfacing.
  }
}

function triggerDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function errorMessage(exc: unknown): string {
  return exc instanceof Error ? exc.message : String(exc);
}

// Bulk course-entry import from the CRM courses API -- see
// app/services/course_entry_import.py for the full server-side design. This
// page drives the same four-stage flow the manual admin form (CourseEntryForm)
// has no reason to know about: sync from CRM -> map each (university, campus)
// group to a real production university -> review a dry-run report -> commit.
export default function CourseEntryImportPage() {
  const [step, setStep] = useState<Step>("sync");
  const [session, setSession] = useState<ImportSession | null>(null);
  const [mapping, setMapping] = useState<ImportMapping>({});
  const [universities, setUniversities] = useState<UniversityOption[] | null>(null);
  const [universitiesError, setUniversitiesError] = useState<string | null>(null);

  const [syncId, setSyncId] = useState<string | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [mappingError, setMappingError] = useState<string | null>(null);

  // Real CRM intakes to scope a sync to (2026-10) -- an admin picking none
  // still pulls everything, the original behavior; picking any narrows the
  // CRM pull itself (a real server-side filter, not a client-side discard
  // after fetching everything -- see courseEntryImport.ts's own comment).
  const [intakes, setIntakes] = useState<IntakeOption[] | null>(null);
  const [intakesError, setIntakesError] = useState<string | null>(null);
  const [selectedIntakeIds, setSelectedIntakeIds] = useState<Set<number>>(new Set());

  const [report, setReport] = useState<ValidationReport | null>(null);
  const [validating, setValidating] = useState(false);
  const [validateError, setValidateError] = useState<string | null>(null);

  const [commitStatus, setCommitStatus] = useState<CommitStatus | null>(null);
  const [commitError, setCommitError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listUniversitiesForCourseEntries()
      .then(setUniversities)
      .catch((exc) => setUniversitiesError(errorMessage(exc)));
  }, []);

  useEffect(() => {
    api
      .listCrmIntakes()
      .then(setIntakes)
      .catch((exc) => setIntakesError(errorMessage(exc)));
  }, []);

  // Resume a still-running sync or commit after a reload/reopened tab --
  // both are real server-side background tasks (see STORAGE_KEY's own
  // comment), so this is purely about the UI finding its way back, not
  // about recovering lost work.
  useEffect(() => {
    const stored = loadStoredRun();
    if (!stored) return;
    if (stored.syncId) {
      setSyncId(stored.syncId);
      setSyncing(true);
      setStep("sync");
    } else if (stored.sessionId && stored.committing) {
      api
        .getSession(stored.sessionId)
        .then((s) => {
          setSession(s);
          setStep("committing");
        })
        .catch(() => saveStoredRun(null));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only restore
  }, []);

  const mappedCount = useMemo(
    () => Object.values(mapping).filter((m) => m.master_university_id || m.skipped).length,
    [mapping],
  );

  async function afterSyncDone(sessionId: string) {
    const created = await api.getSession(sessionId);
    setSession(created);
    // Global mapping, not session-scoped -- previously-decided
    // universities (from this or any earlier session) resolve
    // immediately, no re-asking.
    const existingMapping = await api.getMapping();
    setMapping(existingMapping);
    saveStoredRun(null);
    setStep("mapping");
  }

  async function handleSync() {
    setSyncing(true);
    setSyncError(null);
    setSyncStatus(null);
    try {
      const started = await api.startSyncFromCrm(Array.from(selectedIntakeIds));
      setSyncId(started.sync_id);
      saveStoredRun({ syncId: started.sync_id });
    } catch (exc) {
      setSyncError(errorMessage(exc));
      setSyncing(false);
    }
  }

  // Polls while a sync is running (fresh-started or resumed after a
  // reload) -- the pull itself runs server-side regardless of whether
  // this poll is even happening.
  useEffect(() => {
    if (!syncing || !syncId) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const s = await api.getSyncStatus(syncId);
        if (cancelled) return;
        setSyncStatus(s);
        if (s.status === "done" && s.session_id) {
          setSyncing(false);
          await afterSyncDone(s.session_id);
        } else if (s.status === "failed") {
          setSyncing(false);
          setSyncError(s.error ?? "Sync failed");
          saveStoredRun(null);
        }
      } catch {
        // transient poll failure -- next tick retries, no need to surface
      }
    };
    void poll();
    const interval = setInterval(poll, 1500);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- afterSyncDone is stable enough for this poll loop
  }, [syncing, syncId]);

  async function saveMappingEntry(groupKey: string, entry: MappingEntry) {
    const previous = mapping[groupKey];
    setMapping((prev) => ({ ...prev, [groupKey]: entry }));
    try {
      await api.updateMapping({ [groupKey]: entry });
    } catch (exc) {
      setMapping((prev) => {
        const next = { ...prev };
        if (previous) next[groupKey] = previous;
        else delete next[groupKey];
        return next;
      });
      setMappingError(errorMessage(exc));
    }
  }

  async function runValidate() {
    if (!session) return;
    setValidating(true);
    setValidateError(null);
    try {
      const r = await api.validateSession(session.session_id);
      setReport(r);
      setStep("review");
    } catch (exc) {
      setValidateError(errorMessage(exc));
    } finally {
      setValidating(false);
    }
  }

  async function startCommit() {
    if (!session) return;
    setCommitError(null);
    setCommitStatus({ status: "processing", processed: 0, total: report?.total_rows ?? 0, counts: {}, error: null });
    setStep("committing");
    saveStoredRun({ sessionId: session.session_id, committing: true });
    try {
      await api.commitSession(session.session_id);
    } catch (exc) {
      setCommitError(errorMessage(exc));
    }
  }

  // Polls while committing -- server-side commit runs as a background task
  // (see course_entry_import.py's commit_session docstring), so this is the
  // only way the UI learns it finished. Also the path a reload-resumed
  // "committing" step falls into (session/step restored on mount above).
  useEffect(() => {
    if (step !== "committing" || !session) return;
    let cancelled = false;
    const interval = setInterval(async () => {
      try {
        const status = await api.getCommitStatus(session.session_id);
        if (cancelled) return;
        setCommitStatus(status);
        if (status.status === "done") {
          setStep("done");
          saveStoredRun(null);
        } else if (status.status === "failed") {
          setCommitError(status.error ?? "Import failed");
          saveStoredRun(null);
        }
      } catch {
        // transient poll failure -- next tick retries, no need to surface
      }
    }, 1500);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [step, session]);

  return (
    <div className="w-full max-w-5xl mx-auto pt-[clamp(20px,3vw,34px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5">
      <div>
        <Link
          href="/course-entries"
          className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink-muted hover:text-ink-strong"
        >
          <IconArrowLeft className="h-3.5 w-3.5" />
          Back to Course Entries
        </Link>
        <h1 className="mt-2 font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
          Bulk Import Course Entries
        </h1>
        <p className="mt-1.5 max-w-[65ch] text-[13.5px] text-ink-muted">
          Sync courses from the CRM, map each (university, campus) group to a real university,
          review what would change, then commit.
        </p>
      </div>

      <StepIndicator step={step} />

      {step === "sync" && (
        <SyncStep
          syncing={syncing}
          status={syncStatus}
          error={syncError}
          onSync={handleSync}
          intakes={intakes}
          intakesError={intakesError}
          selectedIntakeIds={selectedIntakeIds}
          onToggleIntake={(id) =>
            setSelectedIntakeIds((prev) => {
              const next = new Set(prev);
              if (next.has(id)) next.delete(id);
              else next.add(id);
              return next;
            })
          }
          onSelectAllIntakes={(ids) => setSelectedIntakeIds(new Set(ids))}
          onClearIntakes={() => setSelectedIntakeIds(new Set())}
        />
      )}

      {step === "mapping" && session && (
        <MappingStep
          session={session}
          mapping={mapping}
          mappedCount={mappedCount}
          universities={universities}
          universitiesError={universitiesError}
          mappingError={mappingError}
          onSave={saveMappingEntry}
          onContinue={runValidate}
          validating={validating}
          validateError={validateError}
        />
      )}

      {step === "review" && report && session && (
        <ReviewStep
          report={report}
          session={session}
          onBack={() => setStep("mapping")}
          onCommit={startCommit}
        />
      )}

      {step === "committing" && (
        <CommittingStep status={commitStatus} error={commitError} onRetry={startCommit} />
      )}

      {step === "done" && commitStatus && <DoneStep status={commitStatus} />}
    </div>
  );
}

// A numbered, connected-line timeline -- deliberately a different SHAPE
// from the segmented filter-tabs used elsewhere (TabsBar: alumni's batch
// tabs, the course-entries picker's status tabs), since this is a
// sequential wizard, not a set of parallel filters, and forcing the same
// underline-tab look onto "you are on step 2 of 4" would be misleading.
// Shares the project's own color tokens (navy-deep active, status-green
// done, ink-subtle/line pending) so it still reads as the same design
// system, just the right shape for "progress through steps" instead of
// "pick one of these categories."
function StepIndicator({ step }: { step: Step }) {
  const steps: { key: Step; label: string }[] = [
    { key: "sync", label: "Sync from CRM" },
    { key: "mapping", label: "Map universities" },
    { key: "review", label: "Review" },
    { key: "committing", label: "Import" },
  ];
  const activeIndex = steps.findIndex(
    (s) => s.key === step || (step === "done" && s.key === "committing"),
  );
  return (
    <div className="flex items-start">
      {steps.map((s, i) => (
        <div key={s.key} className={`flex items-center ${i < steps.length - 1 ? "flex-1" : ""}`}>
          <div className="flex flex-col items-center gap-1.5">
            <span
              className={`flex h-7 w-7 flex-none items-center justify-center rounded-full text-[12px] font-semibold transition-colors ${
                i < activeIndex
                  ? "bg-status-green text-white"
                  : i === activeIndex
                    ? "bg-navy-deep text-white"
                    : "bg-surface text-ink-subtle border border-line"
              }`}
            >
              {i < activeIndex ? <IconCheck className="h-3.5 w-3.5" /> : i + 1}
            </span>
            <span
              className={`whitespace-nowrap text-[11.5px] font-semibold ${
                i <= activeIndex ? "text-ink-strong" : "text-ink-subtle"
              }`}
            >
              {s.label}
            </span>
          </div>
          {i < steps.length - 1 && (
            <span
              className={`mx-2 h-0.5 flex-1 rounded-full transition-colors ${
                i < activeIndex ? "bg-status-green" : "bg-line"
              }`}
              style={{ marginBottom: "20px" }}
            />
          )}
        </div>
      ))}
    </div>
  );
}

function SyncStep({
  syncing,
  status,
  error,
  onSync,
  intakes,
  intakesError,
  selectedIntakeIds,
  onToggleIntake,
  onSelectAllIntakes,
  onClearIntakes,
}: {
  syncing: boolean;
  status: SyncStatus | null;
  error: string | null;
  onSync: () => void;
  intakes: IntakeOption[] | null;
  intakesError: string | null;
  selectedIntakeIds: Set<number>;
  onToggleIntake: (id: number) => void;
  onSelectAllIntakes: (ids: number[]) => void;
  onClearIntakes: () => void;
}) {
  // total_rows is unknown until the CRM's first page reply arrives --
  // shown as an indeterminate pulsing bar until then, then a real percentage.
  const known = status && status.total_rows !== null && status.total_rows > 0;
  const pct = known ? Math.min(100, Math.round((status!.fetched_rows / status!.total_rows!) * 100)) : 0;

  // Only real, currently-open intakes -- real CRM data has 42 total, most
  // of them closed/historical (every 2025 one, several messy near-
  // duplicates like "2026 September" vs "September 2026") and never
  // useful to pick from here, so they're left out entirely rather than
  // just visually de-emphasized.
  const openIntakes = intakes
    ? intakes.filter((i) => i.is_open).sort((a, b) => a.name.localeCompare(b.name))
    : null;
  const allSelected = openIntakes !== null && openIntakes.every((i) => selectedIntakeIds.has(i.id));

  return (
    <section className="bg-white border border-line rounded-xl p-8 flex flex-col items-center gap-4 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-full bg-primary/10 text-primary">
        <IconRefresh className={`h-5 w-5 ${syncing ? "animate-spin" : ""}`} />
      </span>
      <div>
        <div className="font-display text-base font-semibold text-ink-strong">
          Sync courses from CRM
        </div>
        <p className="mt-1 max-w-[50ch] text-[13px] text-ink-muted">
          Pulls courses from the CRM and starts a new import session — no file to choose, this
          always reflects the CRM&apos;s current data. Runs in the background on the server, so it
          keeps going even if you close this tab — reopen this page any time to see where it's at.
        </p>
      </div>

      {!syncing && (
        <div className="w-full max-w-lg text-left">
          <div className="flex items-center justify-between gap-3">
            <div className="text-[13px] font-semibold text-ink-strong">Intakes to pull</div>
            {openIntakes && openIntakes.length > 0 && (
              <button
                type="button"
                onClick={() => (allSelected ? onClearIntakes() : onSelectAllIntakes(openIntakes.map((i) => i.id)))}
                className="text-[12px] font-semibold text-primary hover:underline"
              >
                {allSelected ? "Clear all" : "Select all"}
              </button>
            )}
          </div>

          {intakesError ? (
            <p className="mt-2 text-[12.5px] text-status-red-tint">
              Couldn&apos;t load intakes: {intakesError}. You can still sync everything below.
            </p>
          ) : openIntakes === null ? (
            <p className="mt-2 text-[12.5px] text-ink-faint">Loading intakes…</p>
          ) : openIntakes.length === 0 ? (
            <p className="mt-2 text-[12.5px] text-ink-faint">
              No open intakes found in the CRM right now.
            </p>
          ) : (
            <div className="mt-2 grid max-h-56 grid-cols-2 gap-1.5 overflow-y-auto rounded-xl border border-line bg-surface p-2">
              {openIntakes.map((intake) => {
                const checked = selectedIntakeIds.has(intake.id);
                return (
                  <button
                    key={intake.id}
                    type="button"
                    onClick={() => onToggleIntake(intake.id)}
                    aria-pressed={checked}
                    className={`flex h-9 items-center gap-2 rounded-lg border px-3 text-left text-[12.5px] font-semibold transition-colors ${
                      checked
                        ? "border-primary bg-primary/10 text-primary"
                        : "border-line bg-white text-ink-strong hover:border-primary/40 hover:bg-primary/5"
                    }`}
                  >
                    <span
                      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-[5px] border ${
                        checked ? "border-primary bg-primary text-white" : "border-line bg-white"
                      }`}
                    >
                      {checked && <IconCheck className="h-2.5 w-2.5" />}
                    </span>
                    <span className="truncate">{intake.name}</span>
                  </button>
                );
              })}
            </div>
          )}

          <p className="mt-2 text-[12px] text-ink-faint">
            {selectedIntakeIds.size === 0
              ? "Nothing selected — syncing will pull every course, including old ones."
              : `${selectedIntakeIds.size} intake${selectedIntakeIds.size === 1 ? "" : "s"} selected — only these will be pulled.`}
          </p>
        </div>
      )}

      {syncing ? (
        <div className="w-full max-w-md flex flex-col items-center gap-2">
          <div className="w-full h-2.5 rounded-full bg-surface overflow-hidden">
            <div
              className={`h-full bg-navy-deep transition-all ${known ? "" : "animate-pulse"}`}
              style={{ width: known ? `${pct}%` : "35%" }}
            />
          </div>
          <div className="text-[13px] text-ink-muted">
            {status && status.fetched_rows > 0
              ? known
                ? `${status.fetched_rows} / ${status.total_rows} courses fetched (${pct}%)`
                : `${status.fetched_rows} courses fetched so far…`
              : "Connecting to the CRM…"}
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={onSync}
          className="inline-flex items-center gap-2 h-10 px-5 rounded-xl bg-navy-deep text-white text-[13.5px] font-semibold disabled:opacity-50"
        >
          Sync from CRM
        </button>
      )}

      {error && (
        <div className="w-full rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {error}
        </div>
      )}
    </section>
  );
}

function MappingStep({
  session,
  mapping,
  mappedCount,
  universities,
  universitiesError,
  mappingError,
  onSave,
  onContinue,
  validating,
  validateError,
}: {
  session: ImportSession;
  mapping: ImportMapping;
  mappedCount: number;
  universities: UniversityOption[] | null;
  universitiesError: string | null;
  mappingError: string | null;
  onSave: (groupKey: string, entry: MappingEntry) => void;
  onContinue: () => void;
  validating: boolean;
  validateError: string | null;
}) {
  const [search, setSearch] = useState("");
  const [showUnmappedOnly, setShowUnmappedOnly] = useState(false);

  const groups = session.groups.filter((g) => {
    const entry = mapping[g.key];
    if (showUnmappedOnly && (entry?.master_university_id || entry?.skipped)) return false;
    if (!search.trim()) return true;
    return g.university.toLowerCase().includes(search.trim().toLowerCase());
  });

  // Every group is a real, independent go/skip decision -- committing
  // with groups still undecided is a valid, supported partial import (an
  // admin can map a handful now, come back for the rest later, since
  // mapping decisions persist forever). But leaving the CRM's real total
  // -- most groups, most rows -- silently unmapped and unmentioned is
  // exactly how "only 2 of 343 universities' courses actually imported"
  // happens without anyone noticing until afterward. This confirms the
  // real scale of what will be skipped before Review even loads.
  const unmappedGroups = session.groups.filter((g) => {
    const entry = mapping[g.key];
    return !entry?.master_university_id && !entry?.skipped;
  });
  const unmappedCourseCount = unmappedGroups.reduce((sum, g) => sum + g.course_count, 0);

  function handleContinueClick() {
    if (unmappedGroups.length === 0) {
      onContinue();
      return;
    }
    confirmAction({
      title: "Groups still unmapped",
      description: `${unmappedGroups.length} of ${session.groups.length} groups (${unmappedCourseCount} courses) haven't been mapped or skipped yet -- their courses will NOT be imported this run. You can always sync again later and finish the rest; nothing already mapped is lost. Continue with just what's mapped now?`,
      confirmLabel: "Continue anyway",
      destructive: false,
      onConfirm: onContinue,
    });
  }

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface px-4 py-3">
        <div className="text-[13px] font-semibold text-ink-strong">
          {mappedCount} of {session.groups.length} groups mapped
          <span className="ml-2 font-mono text-[11px] font-normal text-ink-subtle">
            {session.total_rows} total course rows from this sync
          </span>
        </div>
        <label className="flex items-center gap-1.5 text-[12px] font-medium text-ink-muted cursor-pointer">
          <input
            type="checkbox"
            checked={showUnmappedOnly}
            onChange={(e) => setShowUnmappedOnly(e.target.checked)}
            className="h-3.5 w-3.5 accent-primary"
          />
          Show unmapped only
        </label>
      </div>

      <label className="relative block min-w-0">
        <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-placeholder" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Filter groups by university name…"
          className="h-10 w-full rounded-xl border border-line bg-surface pl-10 pr-4 text-[13.5px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary"
        />
      </label>

      {universitiesError && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {universitiesError}
        </div>
      )}
      {mappingError && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {mappingError}
        </div>
      )}

      <div className="max-h-[52vh] overflow-y-auto rounded-xl border border-line bg-white divide-y divide-[#F2F4F8]">
        {groups.length === 0 ? (
          <div className="px-4 py-8 text-center text-[13px] text-ink-muted">
            No groups match the current filter.
          </div>
        ) : (
          groups.map((g) => (
            <GroupRow
              key={g.key}
              group={g}
              entry={mapping[g.key]}
              universities={universities}
              onSave={(entry) => onSave(g.key, entry)}
            />
          ))
        )}
      </div>

      {validateError && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {validateError}
        </div>
      )}

      <div className="flex justify-end">
        <button
          type="button"
          disabled={validating}
          onClick={handleContinueClick}
          className="inline-flex items-center gap-2 h-10 px-5 rounded-xl bg-navy-deep text-white text-[13.5px] font-semibold disabled:opacity-50"
        >
          {validating
            ? "Validating…"
            : unmappedGroups.length > 0
              ? `Continue to Review (${unmappedGroups.length} unmapped)`
              : "Continue to Review"}
        </button>
      </div>
    </section>
  );
}

function GroupRow({
  group,
  entry,
  universities,
  onSave,
}: {
  group: ImportGroup;
  entry: MappingEntry | undefined;
  universities: UniversityOption[] | null;
  onSave: (entry: MappingEntry) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    if (!universities) return [];
    const q = query.trim().toLowerCase();
    const list = q ? universities.filter((u) => u.university_name.toLowerCase().includes(q)) : universities;
    return list.slice(0, 20);
  }, [universities, query]);

  const isMapped = Boolean(entry?.master_university_id);
  const isSkipped = Boolean(entry?.skipped);

  return (
    <div className="px-4 py-3 flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[13.5px] font-semibold text-ink-strong text-pretty">
            {group.university}
            {group.campus && <span className="text-ink-muted font-normal"> — {group.campus}</span>}
          </div>
          <div className="text-[11.5px] text-ink-subtle">
            {group.country || "Unknown country"} · {group.course_count} course
            {group.course_count === 1 ? "" : "s"}
          </div>
        </div>

        <div className="flex items-center gap-2 flex-none">
          {isMapped && (
            <span className="inline-flex items-center gap-1 rounded-full bg-status-green-bg px-2.5 py-1 text-[11.5px] font-semibold text-status-green">
              <IconCheck className="h-3 w-3" />
              {entry?.university_name}
            </span>
          )}
          {isSkipped && (
            <span className="inline-flex items-center gap-1 rounded-full bg-surface border border-line px-2.5 py-1 text-[11.5px] font-semibold text-ink-subtle">
              Skipped
            </span>
          )}
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="h-8 px-3 rounded-lg border border-line bg-surface text-[12px] font-semibold text-ink-nav hover:bg-hover-subtle"
          >
            {isMapped || isSkipped ? "Change" : "Select university"}
          </button>
        </div>
      </div>

      {open && (
        <div className="rounded-xl border border-line bg-surface p-2.5 flex flex-col gap-2">
          <div className="rounded-lg bg-white border border-line px-2.5 py-1.5 text-[12px]">
            <span className="text-ink-subtle">Mapping: </span>
            <span className="font-semibold text-ink-strong">{group.university}</span>
            {group.campus && <span className="text-ink-muted"> — {group.campus}</span>}
          </div>
          <p className="px-0.5 text-[11.5px] text-ink-subtle">
            Production doesn&apos;t track campuses separately — every campus of a university shares
            one record, so pick the university itself, not a specific campus.
          </p>
          <input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search universities…"
            className="h-9 w-full rounded-lg border border-line bg-white px-3 text-[13px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary"
          />
          <div className="max-h-56 overflow-y-auto flex flex-col gap-0.5">
            {universities === null ? (
              <div className="px-2 py-2 text-[12.5px] text-ink-muted">Loading universities…</div>
            ) : filtered.length === 0 ? (
              <div className="px-2 py-2 text-[12.5px] text-ink-muted">No matches — try a different search.</div>
            ) : (
              filtered.map((u) => (
                <button
                  key={u.master_university_id}
                  type="button"
                  title={u.master_university_id}
                  onClick={() => {
                    const save = () => {
                      onSave({
                        master_university_id: u.master_university_id,
                        university_name: u.university_name,
                        skipped: false,
                      });
                      setOpen(false);
                      setQuery("");
                    };
                    // Re-mapping this group away from a DIFFERENT university
                    // it was already pointed at: changing the mapping never
                    // moves or deletes anything already imported under the
                    // old one (there's no automatic way to tell which of
                    // that university's courses came from this CRM group
                    // specifically vs. anywhere else) -- surfaced here, at
                    // the moment it matters, instead of finding out later.
                    // The backend (course_entry_import.update_mapping) now
                    // auto-deletes exactly the right stale courses on save
                    // (crm_university_id-tagged, migration dceef5764d14) --
                    // this confirmation is about that real deletion, not a
                    // "you'll need to clean up yourself" warning anymore.
                    const previousId = entry?.master_university_id;
                    const previous =
                      previousId && previousId !== u.master_university_id
                        ? universities?.find((x) => x.master_university_id === previousId)
                        : null;
                    if (previous && previous.course_entry_count > 0) {
                      confirmAction({
                        title: "This group was already mapped elsewhere",
                        description: `Previously mapped to "${previous.university_name}" (which currently has ${previous.course_entry_count} course entr${previous.course_entry_count === 1 ? "y" : "ies"} in total). Re-mapping to "${u.university_name}" will DELETE every course that was imported from this CRM group under "${previous.university_name}" -- a fresh sync/commit will recreate them correctly under "${u.university_name}" instead. Manually-created entries are never affected.`,
                        confirmLabel: "Re-map and delete the old ones",
                        destructive: true,
                        onConfirm: save,
                      });
                      return;
                    }
                    save();
                  }}
                  className="text-left px-2.5 py-1.5 rounded-lg text-[13px] text-ink-black hover:bg-hover-subtle"
                >
                  {u.university_name}
                  {u.course_entry_count > 0 && (
                    <span className="ml-1.5 font-mono text-[11px] text-ink-subtle">
                      {u.course_entry_count} existing entr{u.course_entry_count === 1 ? "y" : "ies"}
                    </span>
                  )}
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}

const OUTCOME_LABELS: Record<string, string> = {
  would_import: "New course, will be imported",
  imported: "Imported (new course)",
  // A row matching an existing course, but with a real, different value
  // for at least one CRM/CSV-sourced field -- only that field is
  // auto-updated, blank-safe (never erases something already on file).
  would_update: "Existing course, will be updated",
  updated: "Updated in place",
  // Matches an existing course with IDENTICAL values -- a genuine no-op.
  unchanged: "Already up to date (no change)",
  // The same course repeated more than once inside this sync's data
  // (common in real exports) -- only the first copy is ever applied.
  skipped_duplicate_in_csv: "Repeated within this sync (skipped)",
  skipped_unmapped_university: "University not mapped yet",
  skipped_university_marked_skip: "University marked skip",
  skipped_empty_university: "Blank university in synced data",
  skipped_empty_course_name: "Blank course name",
  skipped_empty_degree_level: "Blank degree level",
  skipped_invalid: "Failed validation",
  skipped_fx_error: "Currency conversion failed",
};

function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

function ReviewStep({
  report,
  session,
  onBack,
  onCommit,
}: {
  report: ValidationReport;
  session: ImportSession;
  onBack: () => void;
  onCommit: () => void;
}) {
  const newCount = report.counts["would_import"] ?? 0;
  const updateCount = report.counts["would_update"] ?? 0;
  const willChange = newCount + updateCount;
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);

  async function handleDownload() {
    setDownloading(true);
    setDownloadError(null);
    try {
      const { blob, filename } = await api.downloadValidationCsv(session.session_id);
      triggerDownload(blob, filename);
    } catch (exc) {
      setDownloadError(errorMessage(exc));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface px-4 py-3.5">
        <div className="text-[13.5px] text-ink-strong">
          <span className="font-semibold">{newCount} new</span> and{" "}
          <span className="font-semibold">{updateCount} updated</span> of {report.total_rows} rows.
          Only a few sample rows are shown below per outcome.
        </div>
        <button
          type="button"
          disabled={downloading}
          onClick={handleDownload}
          className="inline-flex flex-none items-center gap-2 h-9 px-4 rounded-xl border border-line bg-white text-[12.5px] font-semibold text-ink-nav hover:bg-hover-subtle disabled:opacity-50"
        >
          {downloading ? "Preparing…" : "Download full report (CSV)"}
        </button>
      </div>
      {downloadError && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {downloadError}
        </div>
      )}

      <div className="rounded-xl border border-line bg-white divide-y divide-[#F2F4F8]">
        {Object.entries(report.counts)
          .sort((a, b) => b[1] - a[1])
          .map(([outcome, count]) => (
            <OutcomeRow key={outcome} outcome={outcome} count={count} samples={report.samples[outcome] ?? []} />
          ))}
      </div>

      <div className="flex justify-between">
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center gap-2 h-10 px-5 rounded-xl border border-line bg-surface text-[13.5px] font-semibold text-ink-nav hover:bg-hover-subtle"
        >
          Back to mapping
        </button>
        <button
          type="button"
          disabled={willChange === 0}
          onClick={onCommit}
          className="inline-flex items-center gap-2 h-10 px-5 rounded-xl bg-navy-deep text-white text-[13.5px] font-semibold disabled:opacity-50"
        >
          Apply {willChange} change{willChange === 1 ? "" : "s"}
        </button>
      </div>
    </section>
  );
}

function OutcomeRow({
  outcome,
  count,
  samples,
}: {
  outcome: string;
  count: number;
  samples: ValidationReport["samples"][string];
}) {
  const [open, setOpen] = useState(false);
  const isGood = outcome === "would_import" || outcome === "imported";
  return (
    <div className="px-4 py-3">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full flex items-center justify-between gap-3"
      >
        <span className="flex items-center gap-2 text-[13.5px] font-semibold text-ink-strong">
          {isGood ? (
            <IconCheck className="h-4 w-4 text-status-green" />
          ) : (
            <IconAlert className="h-4 w-4 text-status-amber" />
          )}
          {outcomeLabel(outcome)}
        </span>
        <span className="font-mono text-[13px] font-semibold text-ink-nav">{count}</span>
      </button>
      {open && samples.length > 0 && (
        <div className="mt-2.5 flex flex-col gap-1.5 rounded-lg bg-surface p-3">
          {samples.map((s) => (
            <div key={s.row_index} className="text-[12px] text-ink-muted">
              <span className="font-mono text-ink-subtle">row {s.row_index}</span> — {s.course_name || "(no name)"}{" "}
              <span className="text-ink-subtle">({s.university})</span>
              {s.flags.length > 0 && (
                <span className="ml-1.5 text-status-amber">[{s.flags.join(", ")}]</span>
              )}
              {s.error && <span className="ml-1.5 text-status-red-tint">{s.error}</span>}
            </div>
          ))}
          {count > samples.length && (
            <div className="text-[11.5px] text-ink-subtle">…and {count - samples.length} more</div>
          )}
        </div>
      )}
    </div>
  );
}

function CommittingStep({
  status,
  error,
  onRetry,
}: {
  status: CommitStatus | null;
  error: string | null;
  onRetry: () => void;
}) {
  const pct = status && status.total > 0 ? Math.round((status.processed / status.total) * 100) : 0;
  return (
    <section className="bg-white border border-line rounded-xl p-8 flex flex-col items-center gap-4 text-center">
      <div className="font-display text-base font-semibold text-ink-strong">Importing course entries…</div>
      <div className="w-full max-w-md h-2.5 rounded-full bg-surface overflow-hidden">
        <div className="h-full bg-navy-deep transition-all" style={{ width: `${pct}%` }} />
      </div>
      <div className="text-[13px] text-ink-muted">
        {status ? `${status.processed} / ${status.total} rows checked` : "Starting…"}
      </div>
      {error && (
        <div className="w-full max-w-md rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[13px] font-semibold text-status-red-tint">
          {error}
          <button
            type="button"
            onClick={onRetry}
            className="ml-3 underline underline-offset-2"
          >
            Retry
          </button>
        </div>
      )}
    </section>
  );
}

function DoneStep({ status }: { status: CommitStatus }) {
  const imported = status.counts["imported"] ?? 0;
  const updated = status.counts["updated"] ?? 0;
  return (
    <section className="bg-white border border-line rounded-xl p-8 flex flex-col items-center gap-4 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-full bg-status-green-bg text-status-green">
        <IconCheck className="h-5 w-5" />
      </span>
      <div className="font-display text-base font-semibold text-ink-strong">
        Imported {imported} new, updated {updated}
      </div>
      <div className="flex flex-wrap justify-center gap-2 text-[12px]">
        {Object.entries(status.counts).map(([outcome, count]) => (
          <span key={outcome} className="rounded-full border border-line bg-surface px-2.5 py-1 text-ink-muted">
            {outcomeLabel(outcome)}: {count}
          </span>
        ))}
      </div>
      <Link
        href="/course-entries"
        className="inline-flex items-center gap-2 h-10 px-5 rounded-xl bg-navy-deep text-white text-[13.5px] font-semibold"
      >
        Back to Course Entries
      </Link>
    </section>
  );
}
