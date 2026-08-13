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
        accept="application/pdf,.pdf"
        className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          void run(`Upload ${file.name}`, async () => {
            try {
              const result = await api.uploadPdf(id, file);
              if (inputRef.current) inputRef.current.value = "";
              return result;
            } catch (exc) {
              const raw = exc instanceof Error ? exc.message : String(exc);
              throw new Error(friendlyUploadError(file.name, raw));
            }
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
