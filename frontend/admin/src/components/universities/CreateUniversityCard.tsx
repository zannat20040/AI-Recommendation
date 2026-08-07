import { useState } from "react";
import { z } from "zod";
import { api } from "@/lib/api";
import { validateCountry } from "@/lib/countries";

const CreateUniversityForm = z.object({
  university_name: z
    .string()
    .trim()
    .min(1, "University name is required")
    .max(255, "University name must be 255 characters or fewer"),
  master_university_id: z
    .string()
    .trim()
    .max(50, "Id must be 50 characters or fewer")
    .regex(/^[a-z0-9][a-z0-9-]*$/i, "Id may only contain letters, digits and dashes")
    .optional()
    .or(z.literal("")),
  country: z
    .string()
    .trim()
    .max(100, "Country must be 100 characters or fewer")
    .optional()
    .or(z.literal(""))
    .transform((value, ctx) => {
      if (!value) return value;
      const result = validateCountry(value);
      if (!result.ok) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: `"${value}" is not a recognized country name`,
        });
        return z.NEVER;
      }
      return result.name;
    }),
});

export function CreateUniversityCard({
  onCreated,
  onError,
  onCancel,
}: {
  onCreated: (name: string, id: string) => Promise<void>;
  onError: (detail: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [country, setCountry] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [creating, setCreating] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const parsed = CreateUniversityForm.safeParse({
      university_name: name,
      master_university_id: id,
      country,
    });
    if (!parsed.success) {
      const errors: Record<string, string> = {};
      for (const issue of parsed.error.issues) {
        errors[String(issue.path[0])] = issue.message;
      }
      setFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    setCreating(true);
    try {
      const created = await api.createUniversity(
        parsed.data.university_name,
        parsed.data.master_university_id || undefined,
        parsed.data.country || undefined,
      );
      setName("");
      setId("");
      setCountry("");
      await onCreated(created.university_name, created.master_university_id);
    } catch (exc) {
      console.error("Create university failed:", exc);
      onError("We couldn't add this university. Please check the details and try again.");
    } finally {
      setCreating(false);
    }
  }

  return (
    <form onSubmit={submit} className="overflow-hidden rounded-xl border border-primary-border bg-surface" noValidate>
      {/* Exact values from the reference HTML's inline styles (not the
          gen-btn/gen-input component bundle -- this banner is hand-styled
          in the source, not a component instance). #0F2450 is a third,
          deeper navy the reference uses only here and on the row Publish
          button -- --color-navy-deep. */}
      <div className="flex items-center gap-2.25 bg-navy-deep px-4.5 py-2.75">
        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#4ade80]" />
        <span className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.14em] text-[#c8d6f2]">
          New record
        </span>
        <span className="ml-auto text-[11.5px] text-[#8fa3cc]">Publishes to the matcher after review</span>
      </div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(190px,1fr))] justify-between items-end gap-3.5 p-4.5">
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">University name</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="University of Example"
            aria-invalid={!!fieldErrors.university_name}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.university_name && (
            <span className="text-xs text-status-red">{fieldErrors.university_name}</span>
          )}
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">Record id (optional)</span>
          <input
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="uni-example"
            aria-invalid={!!fieldErrors.master_university_id}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 font-mono text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.master_university_id && (
            <span className="text-xs text-status-red">{fieldErrors.master_university_id}</span>
          )}
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium text-ink-black">Country (optional)</span>
          <input
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            placeholder="United Kingdom"
            aria-invalid={!!fieldErrors.country}
            className="rounded-md border border-line bg-surface px-3.5 py-2.5 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
          {fieldErrors.country && (
            <span className="text-xs text-status-red">{fieldErrors.country}</span>
          )}
        </label>
        <div className="flex gap-2.25 justify-evenly">
          <button
            type="submit"
            disabled={creating}
            className="inline-flex h-9.5 items-center justify-center whitespace-nowrap rounded-md border border-transparent bg-primary px-4 font-sans text-[15px] font-medium text-white outline-none transition hover:-translate-y-px hover:bg-primary-hover hover:shadow-[0_4px_14px_rgba(23,53,110,0.30)] disabled:opacity-45 focus-visible:shadow-(--shadow-focus-ring)"
          >
            {creating ? "Adding…" : "Add record"}
          </button>
          <button
            type="button"
            onClick={onCancel}
            className="inline-flex h-9.5 items-center justify-center whitespace-nowrap rounded-md border border-transparent bg-transparent px-4 font-sans text-[15px] font-medium text-ink-muted outline-none transition hover:-translate-y-px hover:bg-hover-subtle hover:text-ink-black focus-visible:shadow-(--shadow-focus-ring)"
          >
            Cancel
          </button>
        </div>
      </div>
    </form>
  );
}
