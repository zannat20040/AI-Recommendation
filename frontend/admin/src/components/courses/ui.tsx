"use client";

import type { ReactNode } from "react";

export const inputCls =
  "w-full rounded-badge border border-line bg-surface px-3 py-2 text-sm text-ink outline-none focus:shadow-focus-ring";

export function Card({
  title,
  right,
  children,
}: {
  title: string;
  right?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="rounded-card border border-line bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3">
        <h2 className="text-sm font-semibold text-ink-strong">{title}</h2>
        {right}
      </div>
      <div className="p-5">{children}</div>
    </section>
  );
}

export function Btn({
  children,
  onClick,
  disabled,
  tone = "default",
}: {
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  tone?: "default" | "primary" | "danger";
}) {
  const tones = {
    default: "border border-line bg-surface text-ink hover:bg-hover-subtle",
    primary: "bg-primary text-white hover:bg-primary-hover",
    danger: "border border-status-red text-status-red hover:bg-hover-subtle",
  } as const;
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`rounded-badge px-3 py-1.5 text-xs font-semibold disabled:opacity-50 ${tones[tone]}`}
    >
      {children}
    </button>
  );
}

export function Pill({
  children,
  tone = "muted",
}: {
  children: ReactNode;
  tone?: "muted" | "green" | "amber" | "red";
}) {
  const tones = {
    muted: "border-line text-ink-muted",
    green: "border-status-green text-status-green",
    amber: "border-status-amber text-status-amber",
    red: "border-status-red text-status-red",
  } as const;
  return (
    <span className={`rounded-badge border px-2 py-0.5 text-[11px] font-semibold ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-semibold text-ink-nav">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-ink-subtle">{hint}</span>}
    </label>
  );
}
