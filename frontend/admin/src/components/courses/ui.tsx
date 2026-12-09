"use client";

import Link from "next/link";
import type { ReactNode } from "react";

export const inputCls =
  "w-full rounded-badge border border-line bg-surface px-3 py-2 text-sm text-ink outline-none focus:shadow-focus-ring";

// Same container the Alumni / Records pages use: fluid side padding, 1120px max.
export function Page({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto flex w-full max-w-[1120px] flex-col gap-5.5 px-[clamp(16px,3vw,32px)] pb-22.5 pt-[clamp(22px,3vw,36px)]">
      {children}
    </div>
  );
}

export function PageHeader({
  title,
  subtitle,
  back,
  right,
}: {
  title: string;
  subtitle?: string;
  back?: { href: string; label: string };
  right?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 flex-1 basis-65">
        {back && (
          <Link href={back.href} className="mb-1 inline-block text-xs font-medium text-ink-subtle hover:text-primary hover:underline">
            ← {back.label}
          </Link>
        )}
        <h1 className="m-0 text-balance font-display text-[clamp(23px,3vw,28px)] font-bold leading-[1.15] tracking-[-0.035em] text-ink-strong">
          {title}
        </h1>
        {subtitle && <p className="mb-0 mt-1.5 max-w-[62ch] text-pretty text-[13.5px] text-ink-muted">{subtitle}</p>}
      </div>
      {right}
    </div>
  );
}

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
    <section className="min-w-0 overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EEF0F5] px-5 py-4">
        <h2 className="m-0 font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">{title}</h2>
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
