export function StatusPill({ status }: { status: string }) {
  const active = status === "active";
  return (
    <span
      className={`inline-flex items-center gap-1.25 text-[11px] font-semibold whitespace-nowrap rounded-full py-0.75 px-2.25 ${
        active ? "text-status-green bg-status-green-bg" : "text-status-red bg-status-red/6"
      }`}
    >
      <span className={`h-1.25 w-1.25 rounded-full ${active ? "bg-status-green-dot" : "bg-status-red"}`} />
      {active ? "Active" : status.charAt(0).toUpperCase() + status.slice(1)}
    </span>
  );
}
