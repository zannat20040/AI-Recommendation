export function Tag({ tone = "amber", children }: { tone?: "amber" | "brand"; children: React.ReactNode }) {
  return (
    <span
      className={`self-start whitespace-nowrap rounded-full py-0.5 px-2 text-[10.5px] font-semibold font-mono ${
        tone === "brand" ? "text-brand bg-brand/10" : "text-status-amber bg-status-amber-bg"
      }`}
    >
      {children}
    </span>
  );
}
