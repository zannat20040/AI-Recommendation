const ACCEPTED_EXTENSIONS = [".pdf", ".docx", ".txt"];

// One upload may add up to this much in total, across every file -- not per
// file. Mirrors the backend's STUDENT_MAX_TOTAL_UPLOAD_BYTES.
export const MAX_TOTAL_UPLOAD_BYTES = 25 * 1024 * 1024;

function megabytes(bytes: number): string {
  return (bytes / (1024 * 1024)).toFixed(1);
}

// The file picker's accept= only filters its own dialog; a dragged-in file
// (or "All files" in the dialog) bypasses it, so the same rule is applied to
// whatever actually arrives. Photos/images are deliberately not accepted here.
export function isAcceptedUpload(file: File): boolean {
  const name = file.name.toLowerCase();
  return ACCEPTED_EXTENSIONS.some((ext) => name.endsWith(ext));
}

function UploadIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" class="tw:h-4.5 tw:w-4.5" aria-hidden="true">
      <path d="M12 15V4M8 8l4-4 4 4" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  );
}

export function UploadFilesStep({
  files,
  skippedFiles,
  overLimitFiles,
  onFilesChosen,
  onRemoveFile,
  onContinue,
}: {
  files: File[];
  // names turned away by the last selection (unsupported type), shown once
  skippedFiles: string[];
  // names that did not fit under the 25 MB total, shown once
  overLimitFiles: string[];
  onFilesChosen: (event: Event) => void;
  onRemoveFile: (index: number) => void;
  onContinue: () => void;
}) {
  return (
    <div class="tw:flex tw:flex-col tw:gap-[14px]">
      <p class="tw:text-[13.5px] tw:leading-[1.6] tw:text-widget-ink-nav tw:text-pretty">
        Add your transcript, certificate, CV or IELTS score report. We'll read the details out of them so you don't have to type anything twice.
      </p>
      <label
        class="tw:flex tw:cursor-pointer tw:flex-col tw:items-center tw:gap-2 tw:text-center tw:rounded-xl tw:border-[1.5px] tw:border-dashed tw:border-[#C9D9F2] tw:bg-[#F6F9FF] tw:px-[18px] tw:py-[26px] tw:hover:bg-[#EEF3FC] tw:hover:border-[#9FBBE6]"
        onDragOver={(e) => { e.preventDefault(); }}
        onDrop={(e) => { e.preventDefault(); onFilesChosen({ target: { files: e.dataTransfer?.files ?? null } } as unknown as Event); }}
      >
        <input type="file" multiple accept={ACCEPTED_EXTENSIONS.join(",")} onChange={onFilesChosen} class="tw:hidden" />
        <span class="tw:flex tw:h-10 tw:w-10 tw:items-center tw:justify-center tw:rounded-[11px] tw:bg-widget-surface tw:border tw:border-[#DCE5F5] tw:text-widget-primary">
          <UploadIcon />
        </span>
        <span class="tw:text-[13.5px] tw:font-semibold tw:text-[#0C1730]">Drop files here, or browse</span>
        <span class="tw:text-[11.5px] tw:text-[#8A93A3]">PDF or DOCX · up to 25 MB in total</span>
      </label>

      {skippedFiles.length > 0 && (
        <p role="alert" class="tw:rounded-lg tw:border tw:border-widget-error/25 tw:bg-widget-error-bg tw:px-3 tw:py-2 tw:text-[12.5px] tw:leading-[1.5] tw:text-widget-error-tint">
          Only PDF or DOCX files can be uploaded, so {skippedFiles.length === 1 ? "this file was" : "these files were"} left out: {skippedFiles.join(", ")}
        </p>
      )}

      {overLimitFiles.length > 0 && (
        <p role="alert" class="tw:rounded-lg tw:border tw:border-widget-error/25 tw:bg-widget-error-bg tw:px-3 tw:py-2 tw:text-[12.5px] tw:leading-[1.5] tw:text-widget-error-tint">
          Your files can add up to 25 MB in total, so {overLimitFiles.length === 1 ? "this file" : "these files"} could not be added: {overLimitFiles.join(", ")}
        </p>
      )}

      {files.length > 0 && (
        <p class="tw:text-[11.5px] tw:text-[#8A93A3]">
          {megabytes(files.reduce((n, f) => n + f.size, 0))} MB of 25 MB used
        </p>
      )}

      {files.length > 0 && (
        <ul class="tw:m-0 tw:flex tw:flex-col tw:list-none tw:gap-2 tw:p-0">
          {files.map((f, i) => (
            <li key={`${f.name}-${f.size}-${f.lastModified}`} class="tw:flex tw:items-center tw:gap-[11px] tw:rounded-[9px] tw:border tw:border-[#E9EDF5] tw:bg-[#FBFCFE] tw:px-3 tw:py-[9px]">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#94A0B4" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="tw:shrink-0"><path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v5h5"></path></svg>
              <span class="tw:min-w-0 tw:flex-1 tw:truncate tw:text-[12.5px] tw:text-[#2B3B57]">{f.name}</span>
              <span class="tw:shrink-0 tw:inline-flex tw:items-center tw:gap-[6px] tw:text-[11.5px] tw:font-semibold tw:text-widget-success">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>Ready
              </span>
              <button type="button" onClick={() => onRemoveFile(i)} aria-label={`Remove ${f.name}`} class="tw:flex tw:h-[26px] tw:w-[26px] tw:shrink-0 tw:items-center tw:justify-center tw:rounded-md tw:border tw:border-widget-border tw:bg-widget-surface tw:text-[#8A93A3] tw:hover:bg-[#FEF3F5] tw:hover:border-[#F5D3DA] tw:hover:text-[#D6224A]">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
              </button>
            </li>
          ))}
        </ul>
      )}

      <button
        type="button"
        disabled={files.length === 0}
        onClick={onContinue}
        class="tw:h-[42px] tw:w-full tw:rounded-lg tw:border-0 tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:outline-none tw:hover:brightness-110 tw:disabled:cursor-not-allowed"
        style={{ background: files.length === 0 ? "#B9C2D2" : "#0F2450" }}
      >
        {files.length ? `Continue with ${files.length} ${files.length === 1 ? "file" : "files"}` : "Add a file to continue"}
      </button>
    </div>
  );
}
