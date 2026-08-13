import { useState } from "react";
import { api, type PendingDeltaField } from "@/lib/api";
import { IconAlert, IconEdit } from "@/components/icons";
import { SmallButton } from "./SmallButton";
import type { RunFn } from "./types";

export function DeltaCard({
  id,
  fields,
  latestError,
  busy,
  run,
}: {
  id: string;
  fields: PendingDeltaField[];
  latestError: string | null;
  busy: boolean;
  run: RunFn;
}) {
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editValue, setEditValue] = useState("");

  function resolve(fieldId: number, action: "keep" | "accept" | "edit", value?: unknown) {
    void run("Field resolved", () => api.resolveDeltaField(id, fieldId, action, value));
    setEditingId(null);
  }

  if (fields.length === 0 && !latestError) {
    return (
      <section className="bg-white border border-line rounded-xl overflow-hidden">
        <div className="py-4 px-5 border-b border-[#EEF0F5]">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Fact-check review
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Flags raised when something looks off or out of date — pick which value to keep.
          </div>
        </div>
        <div className="py-5.5 px-5 flex items-center gap-2.25">
          <span className="h-1.5 w-1.5 rounded-full bg-status-green-dot" />
          <span className="text-[12.5px] text-ink-muted">
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      </section>
    );
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Fact-check review
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Flags raised when something looks off or out of date — pick which value to keep.
        </div>
      </div>
      {latestError && (
        <div className="mt-4 mx-5 flex items-start gap-2.5 rounded-badge border border-status-red/30 bg-status-red/10 py-3 px-3.5 text-[12px] font-medium text-status-red-tint">
          <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            We couldn&apos;t check this university for updates last time: {latestError} — re-scrape
            to retry.
          </span>
        </div>
      )}
      {fields.length === 0 ? (
        <div className="py-5.5 px-5 flex items-center gap-2.25">
          <span className="h-1.5 w-1.5 rounded-full bg-status-green-dot" />
          <span className="text-[12.5px] text-ink-muted">
            Nothing pending — every flagged field has been resolved.
          </span>
        </div>
      ) : (
        <div className="flex flex-col">
          {fields.map((field, i) => {
            const isNew = field.current === null;
            const isEditing = editingId === field.id;
            return (
              <div
                key={field.id}
                className={`flex flex-wrap items-center gap-4 py-3.5 px-5 ${i > 0 ? "border-t border-[rgba(228,231,239,.40)]" : ""}`}
              >
                <div className="flex items-center gap-2">
                  <span className={`h-1.5 w-1.5 rounded-full ${isNew ? "bg-brand" : "bg-health-amber"}`} />
                  <span className="font-mono text-[12px] font-semibold text-ink/85">
                    {field.field_name}
                  </span>
                </div>
                <div className="flex flex-1 items-center gap-2.5 text-[13px] text-ink-muted">
                  <span>{field.current === null ? "—" : String(field.current)}</span>
                  <span className="text-ink-muted/40">→</span>
                  {isEditing ? (
                    <input
                      autoFocus
                      value={editValue}
                      aria-label={`edited value for ${field.field_name}`}
                      onChange={(e) => setEditValue(e.target.value)}
                      className="w-32 h-8 rounded-[7px] border border-primary bg-white px-2.5 text-[13px] text-ink outline-none"
                    />
                  ) : (
                    <span className="rounded-[7px] bg-navy-deep/10 py-1 px-2.5 text-[13px] font-semibold text-navy-deep">
                      {String(field.proposed)}
                    </span>
                  )}
                </div>
                <div className="ml-auto flex flex-wrap gap-1.5">
                  {isEditing ? (
                    <>
                      <SmallButton
                        label="Save"
                        onClick={() => resolve(field.id, "edit", editValue)}
                        disabled={busy}
                        className="bg-navy-deep text-white border border-transparent"
                      />
                      <SmallButton
                        label="Cancel"
                        onClick={() => setEditingId(null)}
                        className="bg-transparent text-ink-muted border border-line"
                      />
                    </>
                  ) : (
                    <>
                      <SmallButton
                        label="Keep current"
                        onClick={() => resolve(field.id, "keep")}
                        disabled={busy}
                        className="bg-transparent text-ink-muted border border-line"
                      />
                      <SmallButton
                        label="Accept"
                        onClick={() => resolve(field.id, "accept")}
                        disabled={busy}
                        className="bg-navy-deep text-white border border-transparent"
                      />
                      <SmallButton
                        label="Edit"
                        icon={<IconEdit className="h-3 w-3" />}
                        onClick={() => {
                          setEditValue(String(field.proposed));
                          setEditingId(field.id);
                        }}
                        disabled={busy}
                        className="bg-transparent text-primary border border-primary/40"
                      />
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
