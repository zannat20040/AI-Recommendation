export function EmptyBlock({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="py-12 px-5 text-center">
      <div className="font-display text-[15px] font-semibold text-ink-strong">{title}</div>
      {hint && <div className="mt-1.25 text-[12.5px] text-ink-faint">{hint}</div>}
    </div>
  );
}
