import { useRef } from "react";
import { api } from "@/lib/api";
import { IconUpload } from "@/components/icons";
import type { RunFn } from "./types";

function friendlyUploadError(filename: string, raw: string): string {
  const tooLarge = raw.match(/^PDF is \d+ bytes; the limit is (\d+)$/);
  if (tooLarge) {
    const limitMb = Math.round(Number(tooLarge[1]) / (1024 * 1024));
    return `"${filename}" exceeds the ${limitMb}MB limit — compress it or split into separate files and try again.`;
  }
  if (raw.startsWith("not a valid PDF")) {
    return `"${filename}" doesn't look like a valid PDF — check the file and try again.`;
  }
  return raw;
}

export function UploadPdfControl({ id, busy, run }: { id: string; busy: boolean; run: RunFn }) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept="application/pdf,.pdf"
        className="hidden"
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          if (files.length === 0) return;
          const label = files.length === 1 ? `Upload ${files[0].name}` : `Upload ${files.length} PDFs`;
          void run(label, async () => {
            // Concurrent save_pdf() calls are real-verified safe (each opens
            // its own DB connection, pdf_id is a per-call random UUID, no
            // shared mutable state) -- parallel, not sequential, so the
            // admin isn't waiting N x as long for N files.
            const settled = await Promise.allSettled(files.map((file) => api.uploadPdf(id, file)));
            if (inputRef.current) inputRef.current.value = "";

            const succeeded: unknown[] = [];
            const failures: { file: File; raw: string }[] = [];
            settled.forEach((outcome, i) => {
              if (outcome.status === "fulfilled") {
                succeeded.push(outcome.value);
              } else {
                const raw = outcome.reason instanceof Error ? outcome.reason.message : String(outcome.reason);
                failures.push({ file: files[i], raw });
              }
            });

            if (failures.length === 0) {
              // Single-file case returns the real result unchanged (same
              // shape run()/summarize() already handled before this change);
              // multi-file success gets an explicit summary detail.
              return succeeded.length === 1 ? succeeded[0] : { detail: `Uploaded ${succeeded.length} PDFs` };
            }

            if (succeeded.length === 0) {
              // All failed -- single-file wording matches today's message
              // exactly; multi-file lists each failure by name.
              throw new Error(
                files.length === 1
                  ? friendlyUploadError(files[0].name, failures[0].raw)
                  : `All ${files.length} uploads failed: ` +
                      failures.map(({ file, raw }) => friendlyUploadError(file.name, raw)).join("; "),
              );
            }

            // Partial failure: something real changed (worth refreshing),
            // so this resolves rather than throws -- a per-file breakdown of
            // what didn't make it, not just a bare failure count.
            return {
              detail:
                `${succeeded.length} of ${files.length} uploaded — ${failures.length} failed: ` +
                failures.map(({ file, raw }) => friendlyUploadError(file.name, raw)).join("; "),
            };
          });
        }}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        className={`inline-flex items-center gap-1.5 h-9.5 px-3.5 rounded-[7px] border border-line bg-white text-primary font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#EEF2FB] hover:border-[#B9C7E6] ${busy ? "opacity-50" : "opacity-100"}`}
      >
        <IconUpload className="h-3.5 w-3.5" />
        Upload PDF
      </button>
    </div>
  );
}
