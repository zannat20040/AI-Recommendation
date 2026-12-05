import { useState } from "react";
import { api, type PdfRow } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { IconChevronLeft, IconChevronRight, IconSearch } from "@/components/icons";
import { StatusPill } from "./StatusPill";
import { SmallButton } from "./SmallButton";
import { UploadPdfControl } from "./UploadPdfControl";
import type { RunFn } from "./types";

const PER_PAGE = 10;

export function PdfsCard({
  id,
  pdfs,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  pdfs: PdfRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<string>;
  onToggle: (pdfId: string) => void;
}) {
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [openPdf, setOpenPdf] = useState<string | null>(null);
  const [content, setContent] = useState<Record<string, string>>({});
  const [loadError, setLoadError] = useState<string | null>(null);

  async function toggleContent(pdfId: string) {
    if (openPdf === pdfId) {
      setOpenPdf(null);
      return;
    }
    setOpenPdf(pdfId);
    setLoadError(null);
    if (content[pdfId] !== undefined) return;
    try {
      const c = await api.pdfContent(id, pdfId);
      setContent((prev) => ({ ...prev, [pdfId]: c.extracted_text }));
    } catch (exc) {
      setLoadError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  const filtered = pdfs.filter((pdf) => {
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    return (pdf.original_filename + " " + pdf.pdf_id).toLowerCase().includes(q);
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = filtered.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);
  const pageFrom = filtered.length === 0 ? 0 : (currentPage - 1) * PER_PAGE + 1;
  const pageTo = Math.min(currentPage * PER_PAGE, filtered.length);

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      {/* Card header */}
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div className="min-w-50">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Uploaded documents
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Brochures and fee schedules we&apos;ve read for facts.
          </div>
        </div>
        <div className="ml-auto">
          <UploadPdfControl id={id} busy={busy} run={run} />
        </div>
      </div>

      {pdfs.length === 0 ? (
        <p className="p-5 text-[13px] text-ink-muted">No PDFs uploaded.</p>
      ) : (
        <>
          {/* Search */}
          <div className="py-3 px-5 border-b border-[#EEF0F5]">
            <label className="relative block min-w-0">
              <IconSearch className="pointer-events-none absolute left-3.5 top-1/2 h-4.5 w-4.5 -translate-y-1/2 text-ink-placeholder" />
              <input
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setPage(1);
                }}
                placeholder="Search by filename or id…"
                aria-label="Search PDFs"
                className="h-11 w-full rounded-xl border border-line bg-surface pl-11 pr-4 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
              />
            </label>
          </div>

          {filtered.length === 0 ? (
            <p className="p-5 text-[13px] text-ink-muted">No PDFs match &quot;{search}&quot;.</p>
          ) : (
            <div className="flex flex-col">
              {paginated.map((pdf, pi) => (
                <div
                  key={pdf.pdf_id}
                  className={`flex flex-wrap items-center gap-3 py-3 px-5 ${pi < paginated.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
                >
                  {pdf.status === "active" && (
                    <input
                      type="checkbox"
                      aria-label={`select ${pdf.original_filename} for scrape`}
                      checked={selected.has(pdf.pdf_id)}
                      onChange={() => onToggle(pdf.pdf_id)}
                      className="h-3.75 w-3.75 flex-none accent-primary cursor-pointer"
                    />
                  )}
                  <div className="flex-[1_1_260px] min-w-0">
                    <div className="flex flex-wrap items-center gap-2.25">
                      <span
                        className={`text-[13px] font-semibold text-pretty ${
                          pdf.already_scraped ? "text-status-green" : "text-ink-strong"
                        }`}
                        title={pdf.already_scraped ? "Already scraped" : "Not scraped yet"}
                      >
                        {pdf.original_filename}
                      </span>
                      <span className="font-mono text-[11px] text-ink-subtle">{pdf.pdf_id}</span>
                      {pdf.orphaned_staging_count > 0 && (
                        <span
                          className="inline-flex items-center rounded-full border border-status-red-line bg-status-red-bg px-2 py-0.5 text-[10.5px] font-semibold text-status-red-tint"
                          title="These staged chunks have no Pinecone vector — this is what's blocking Publish"
                        >
                          {pdf.orphaned_staging_count} orphaned
                        </span>
                      )}
                    </div>
                  </div>
                  <StatusPill status={pdf.status} />
                  <SmallButton
                    label={openPdf === pdf.pdf_id ? "Hide text" : "View text"}
                    onClick={() => void toggleContent(pdf.pdf_id)}
                    className="bg-white text-ink-strong border border-line"
                  />
                  {pdf.status === "active" ? (
                    <SmallButton
                      label="Remove"
                      onClick={() =>
                        confirmAction({
                          description:
                            "Remove this PDF? Its staged chunks are retired (restorable, not deleted).",
                          confirmLabel: "Remove",
                          onConfirm: () => run("Remove PDF", () => api.removePdf(id, pdf.pdf_id)),
                        })
                      }
                      disabled={busy}
                      className="bg-white text-status-red border border-status-red-line"
                    />
                  ) : (
                    <SmallButton
                      label="Restore"
                      onClick={() => run("Restore PDF", () => api.restorePdf(id, pdf.pdf_id))}
                      disabled={busy}
                      className="bg-transparent text-ink-muted border border-line"
                    />
                  )}
                  {openPdf === pdf.pdf_id && (
                    <div className="basis-full">
                      {loadError ? (
                        <p className="m-0 text-[12px] text-status-red">{loadError}</p>
                      ) : content[pdf.pdf_id] === undefined ? (
                        <p className="m-0 text-[12px] text-ink-faint">Loading…</p>
                      ) : (
                        <pre className="m-0 max-h-96 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-surface-subtle p-3 font-mono text-[12px] text-ink">
                          {content[pdf.pdf_id] || "(no text could be read from this PDF)"}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Pagination — plain in-flow footer, not sticky/fixed: this card
              is nested content inside the university detail page, not a
              dedicated full-page list. */}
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
    </section>
  );
}
