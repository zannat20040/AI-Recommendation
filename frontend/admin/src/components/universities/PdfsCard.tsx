import { useState } from "react";
import { api, type PdfRow } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { StatusPill } from "./StatusPill";
import { SmallButton } from "./SmallButton";
import { Tag } from "./Tag";
import { SectionReviewPanel } from "./SectionReviewPanel";
import { UploadPdfControl } from "./UploadPdfControl";
import type { RunFn } from "./types";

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
  selected: Set<number>;
  onToggle: (sectionId: number) => void;
}) {
  const [reviewOpenPdfId, setReviewOpenPdfId] = useState<string | null>(null);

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
        pdfs.map((pdf, pi) => (
          <div key={pdf.pdf_id} className={pi < pdfs.length - 1 ? "border-b border-[#EEF0F5]" : ""}>
            {/* PDF info bar */}
            <div className="py-4 px-5 flex flex-wrap items-center gap-3 border-b border-[#EEF0F5]">
              <div className="flex-[1_1_240px] min-w-0">
                <div className="flex flex-wrap items-center gap-2.25">
                  <span className="text-[13px] font-semibold text-ink-strong">
                    {pdf.original_filename}
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle">
                    {pdf.pdf_id}
                  </span>
                </div>
                <div className="mt-1 text-[11.5px] text-[#8A93A3]">
                  PDF only · max 25 MB · sections are selected for scraping after upload
                </div>
              </div>
              <StatusPill status={pdf.status} />
              {pdf.status === "active" && (
                <SmallButton
                  label="Review sections"
                  onClick={() =>
                    setReviewOpenPdfId(reviewOpenPdfId === pdf.pdf_id ? null : pdf.pdf_id)
                  }
                  disabled={busy}
                  className="bg-[#FFFDF7] text-status-amber border border-[#EADFC4]"
                />
              )}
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
            </div>

            {/* Section review panel */}
            {pdf.status === "active" && reviewOpenPdfId === pdf.pdf_id && (
              <div className="px-5 pb-4">
                <SectionReviewPanel
                  id={id}
                  pdfId={pdf.pdf_id}
                  busy={busy}
                  run={run}
                  onClose={() => setReviewOpenPdfId(null)}
                />
              </div>
            )}

            {/* Sections table */}
            {pdf.sections.length > 0 && (
              <div className="flex flex-col">
                <div className="flex items-center gap-3 py-2.5 px-5 bg-surface-subtle border-b border-[#EEF0F5]">
                  {/* Real fix (2026-08-06): this checkbox column existed
                      before the manual UI edit and fed selectedSectionIds ->
                      "Refresh selected" -> a PDF-section-only selective
                      scrape. The edit dropped the <input> itself from every
                      row here while leaving the onToggle/selected props,
                      the parent state, and the "Refresh selected" button's
                      request-building logic all untouched -- so the
                      capability was never actually removed from the
                      backend/state layer, only the control a user would
                      click was missing from the DOM. */}
                  <span className="w-5" />
                  <span className="w-6.5 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    #
                  </span>
                  <span className="flex-1 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Heading
                  </span>
                  <span className="w-22.5 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Type
                  </span>
                  <span className="w-18 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Status
                  </span>
                  <span className="w-19 text-right text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-subtle">
                    Actions
                  </span>
                </div>
                <ul>
                {pdf.sections.map((section, si) => (
                  <li
                    key={section.id}
                    className={`flex items-center gap-3 py-3 px-5 hover:bg-[#FBFCFE] ${si < pdf.sections.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
                  >
                    <span className="w-5 flex items-center">
                      {section.status === "active" && pdf.status === "active" && (
                        <input
                          type="checkbox"
                          aria-label={`select section ${section.section_index} for scrape`}
                          checked={selected.has(section.id)}
                          onChange={() => onToggle(section.id)}
                          className="h-3.75 w-3.75 accent-primary cursor-pointer"
                        />
                      )}
                    </span>
                    <span className="w-6.5 font-mono text-[11.5px] text-ink-subtle">
                      {section.section_index}
                    </span>
                    <span className="flex-1 min-w-0 text-[12.5px] text-ink text-pretty">
                      {section.heading ?? <em className="text-ink-muted">preamble</em>}
                    </span>
                    <span className="w-22.5">
                      {section.data_type ? (
                        <Tag>{section.data_type}</Tag>
                      ) : (
                        <span className="text-[11px] text-ink-subtle">untagged</span>
                      )}
                    </span>
                    <span className="w-18">
                      <StatusPill status={section.status} />
                    </span>
                    <span className="w-19 flex justify-end">
                      {section.status === "active" ? (
                        <SmallButton
                          label="Remove"
                          onClick={() =>
                            run("Remove section", () => api.removeSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          className="bg-white text-status-red border border-status-red-line"
                        />
                      ) : (
                        <SmallButton
                          label="Restore"
                          onClick={() =>
                            run("Restore section", () => api.restoreSection(id, pdf.pdf_id, section.id))
                          }
                          disabled={busy}
                          className="bg-transparent text-ink-muted border border-line"
                        />
                      )}
                    </span>
                  </li>
                ))}
                </ul>
              </div>
            )}
          </div>
        ))
      )}
    </section>
  );
}
