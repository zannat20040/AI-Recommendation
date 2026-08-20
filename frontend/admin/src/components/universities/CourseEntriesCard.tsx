import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type CourseEntry, type CourseEntryFields } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { IconChevronLeft, IconChevronRight, IconPlus, IconSearch } from "@/components/icons";
import { SmallButton } from "./SmallButton";
import { CourseEntryForm } from "./CourseEntryForm";

const PER_PAGE = 10;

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
  return exc instanceof ApiError ? exc.message : exc instanceof Error ? exc.message : String(exc);
}

export function CourseEntriesCard({ id }: { id: string }) {
  const [entries, setEntries] = useState<CourseEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [editingEntry, setEditingEntry] = useState<CourseEntry | null>(null);

  async function refresh() {
    try {
      const list = await api.listCourseEntries(id);
      setEntries(list);
    } catch (exc) {
      toast.error(`Couldn't load courses: ${errorMessage(exc)}`);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const filtered = entries.filter((entry) => {
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    return (entry.course_name + " " + entry.degree_level).toLowerCase().includes(q);
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = filtered.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);
  const pageFrom = filtered.length === 0 ? 0 : (currentPage - 1) * PER_PAGE + 1;
  const pageTo = Math.min(currentPage * PER_PAGE, filtered.length);

  async function handleSubmit(fields: CourseEntryFields) {
    try {
      if (editingEntry) {
        await api.updateCourseEntry(id, editingEntry.id, fields);
        toast.success(`${fields.course_details.course_name} updated.`);
      } else {
        await api.createCourseEntry(id, fields);
        toast.success(`${fields.course_details.course_name} added.`);
      }
      setFormOpen(false);
      setEditingEntry(null);
      await refresh();
    } catch (exc) {
      toast.error(errorMessage(exc));
    }
  }

  async function handleDelete(entry: CourseEntry) {
    setBusy(true);
    try {
      await api.deleteCourseEntry(id, entry.id);
      toast.success(`${entry.course_name} deleted.`);
      await refresh();
    } catch (exc) {
      toast.error(errorMessage(exc));
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadPdf(entry: CourseEntry) {
    setBusy(true);
    try {
      const { blob, filename } = await api.downloadCoursePdf(id, entry.id);
      triggerDownload(blob, filename);
    } catch (exc) {
      toast.error(`Couldn't generate the PDF: ${errorMessage(exc)}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadZip() {
    setBusy(true);
    try {
      const { blob, filename } = await api.downloadCoursesZip(id);
      triggerDownload(blob, filename);
    } catch (exc) {
      toast.error(`Couldn't generate the ZIP: ${errorMessage(exc)}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div className="min-w-50">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Course PDFs
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Structured per-course data sheets — a PDF is generated fresh, from current data, every download.
          </div>
        </div>
        <div className="ml-auto flex gap-2">
          {entries.length > 0 && (
            <SmallButton
              label="Download all as ZIP"
              onClick={handleDownloadZip}
              disabled={busy}
              className="bg-white text-ink-nav border border-line"
            />
          )}
          <SmallButton
            label="Add course"
            icon={<IconPlus className="h-3 w-3" />}
            onClick={() => {
              setEditingEntry(null);
              setFormOpen(true);
            }}
            disabled={busy}
            className="bg-navy-deep text-white border border-transparent"
          />
        </div>
      </div>

      {loading ? (
        <p className="p-5 text-[13px] text-ink-muted">Loading…</p>
      ) : entries.length === 0 ? (
        <p className="p-5 text-[13px] text-ink-muted">No courses added yet.</p>
      ) : (
        <>
          <div className="py-3 px-5 border-b border-[#EEF0F5]">
            <label className="relative block min-w-0">
              <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
              <input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setPage(1);
                }}
                placeholder="Search by course name or degree level…"
                aria-label="Search courses"
                className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-4 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
              />
            </label>
          </div>

          {filtered.length === 0 ? (
            <p className="p-5 text-[13px] text-ink-muted">No courses match &quot;{search}&quot;.</p>
          ) : (
            <div className="flex flex-col">
              {paginated.map((entry, pi) => (
                <div
                  key={entry.id}
                  className={`flex flex-wrap items-center gap-3 py-3 px-5 ${pi < paginated.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
                >
                  <div className="flex-[1_1_260px] min-w-0">
                    <div className="flex flex-wrap items-center gap-2.25">
                      <span className="text-[13px] font-semibold text-ink-strong text-pretty">
                        {entry.course_name}
                      </span>
                      <span className="font-mono text-[11px] text-ink-subtle">{entry.degree_level}</span>
                    </div>
                    <div className="mt-0.5 text-[12px] text-ink-faint">
                      £{entry.fields.fees.tuition_annual_gbp.toLocaleString()}/year · {entry.fields.course_details.campus}
                    </div>
                  </div>
                  <SmallButton
                    label="Download PDF"
                    onClick={() => handleDownloadPdf(entry)}
                    disabled={busy}
                    className="bg-white text-ink-nav border border-line"
                  />
                  <SmallButton
                    label="Edit"
                    onClick={() => {
                      setEditingEntry(entry);
                      setFormOpen(true);
                    }}
                    disabled={busy}
                    className="bg-white text-ink-nav border border-line"
                  />
                  <SmallButton
                    label="Delete"
                    onClick={() =>
                      confirmAction({
                        description: `Permanently delete ${entry.course_name}? This can't be undone.`,
                        confirmLabel: "Delete",
                        onConfirm: () => handleDelete(entry),
                      })
                    }
                    disabled={busy}
                    className="bg-white text-status-red border border-status-red-line"
                  />
                </div>
              ))}
            </div>
          )}

          {filtered.length > 0 && (
            <div className="border-t border-line px-5 min-h-14 flex flex-wrap items-center justify-between gap-3">
              <div className="text-[12.5px] text-ink-faint whitespace-nowrap py-2">
                Showing{" "}
                <span className="font-mono font-semibold text-ink">
                  {pageFrom}–{pageTo}
                </span>{" "}
                of <span className="font-mono font-semibold text-ink">{filtered.length}</span>
              </div>
              <div className="flex flex-wrap items-center justify-end gap-1.5 py-2">
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={currentPage <= 1}
                  className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
                >
                  <IconChevronLeft className="h-3.25 w-3.25" />
                  Previous
                </button>
                <span className="font-mono text-xs font-semibold text-ink-nav px-1">
                  {currentPage} / {totalPages}
                </span>
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={currentPage >= totalPages}
                  className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
                >
                  Next
                  <IconChevronRight className="h-3.25 w-3.25" />
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {formOpen && (
        <CourseEntryForm
          editingEntry={editingEntry}
          onSubmit={handleSubmit}
          onCancel={() => {
            setFormOpen(false);
            setEditingEntry(null);
          }}
        />
      )}
    </section>
  );
}
