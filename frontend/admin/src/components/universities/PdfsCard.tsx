import { api, type PdfRow } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { StatusPill } from "./StatusPill";
import { SmallButton } from "./SmallButton";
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
  selected: Set<string>;
  onToggle: (pdfId: string) => void;
}) {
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
        <div className="flex flex-col">
          {pdfs.map((pdf, pi) => (
            <div
              key={pdf.pdf_id}
              className={`flex flex-wrap items-center gap-3 py-3 px-5 ${pi < pdfs.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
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
                  <span className="text-[13px] font-semibold text-ink-strong text-pretty">
                    {pdf.original_filename}
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle">{pdf.pdf_id}</span>
                </div>
              </div>
              <StatusPill status={pdf.status} />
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
          ))}
        </div>
      )}
    </section>
  );
}
