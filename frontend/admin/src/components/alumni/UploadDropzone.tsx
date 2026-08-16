export function UploadDropzone({
  uploading,
  onFilesSelected,
  accept = ".pdf,.txt,.docx",
  label = "Drop all of one student's files here, or",
  uploadingLabel = "Uploading and extracting…",
  hint = "pdf · txt · docx",
}: {
  uploading: boolean;
  onFilesSelected: (fileList: FileList | null) => void;
  accept?: string;
  label?: string;
  uploadingLabel?: string;
  hint?: string;
}) {
  return (
    <label
      className={`flex items-center gap-3 border border-dashed border-primary-border rounded-[10px] py-3.25 px-4 bg-white transition-[border-color,background] duration-[.12s] ease-[ease] hover:border-primary hover:bg-[#F7F9FF] ${uploading ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
    >
      <input
        type="file"
        multiple
        accept={accept}
        disabled={uploading}
        onChange={(event) => {
          onFilesSelected(event.target.files);
          event.target.value = "";
        }}
        className="hidden"
      />
      {uploading ? (
        <>
          <span className="inline-block h-4 w-4 flex-none border-2 border-line border-t-primary rounded-full animate-[spin_0.8s_linear_infinite]" />
          <span className="text-[13px] font-semibold text-primary">{uploadingLabel}</span>
        </>
      ) : (
        <>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#7D8799" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="flex-none"><path d="M12 16V4"></path><path d="m7 9 5-5 5 5"></path><path d="M20 16v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3"></path></svg>
          <span className="text-[13px] text-ink-nav">
            {label} <span className="text-primary font-semibold">browse</span>
          </span>
        </>
      )}
      <span className="ml-auto font-mono text-[11px] text-ink-subtle">{hint}</span>
    </label>
  );
}
