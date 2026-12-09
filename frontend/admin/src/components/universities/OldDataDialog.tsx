"use client";

import { useEffect, useState } from "react";
import { z } from "zod";
import { api, type OldDataPreview } from "@/lib/api";

export function OldDataDialog({
  universityId,
  universityName,
  onClose,
  onConfirm,
}: {
  universityId: string;
  universityName: string;
  onClose: () => void;
  onConfirm: (confirmName: string, includeRequirements: boolean) => void;
}) {
  const [preview, setPreview] = useState<OldDataPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [includeRequirements, setIncludeRequirements] = useState(false);

  useEffect(() => {
    api
      .previewOldData(universityId)
      .then(setPreview)
      .catch((exc: unknown) => setError(exc instanceof Error ? exc.message : String(exc)));
  }, [universityId]);

  const nameMatches = z.literal(universityName.trim()).safeParse(typed.trim()).success;
  const rows: [string, number][] = preview
    ? [
        ["Website links", preview.links],
        ["Uploaded PDFs", preview.pdfs],
        ["Live search chunks", preview.live_chunks],
        ["Other chunks (staged or retired)", preview.other_chunks],
        ["Old course entries", preview.course_entries],
      ]
    : [];
  const nothing =
    preview !== null &&
    rows.every(([, count]) => count === 0) &&
    !(includeRequirements && preview.requirement_values > 0);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/65 p-6"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Delete old data"
        className="flex w-full max-w-120 flex-col gap-3.5 rounded-2xl border border-line bg-surface p-5 text-[13px] text-ink-black shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="m-0 text-[16px] font-bold">Delete old data</h2>
        <p className="m-0">
          Permanently deletes the data from before the course intake system. The university,
          its course intakes and their data stay. This can&apos;t be undone.
        </p>

        {error && <p className="m-0 text-status-red">{error}</p>}
        {!preview && !error && <p className="m-0">Counting…</p>}

        {preview && (
          <>
            <ul className="m-0 list-none rounded-xl border border-line p-3">
              {rows.map(([label, count]) => (
                <li key={label} className="flex justify-between py-0.5">
                  <span>{label}</span>
                  <strong>{count}</strong>
                </li>
              ))}
            </ul>

            {preview.new_live_chunks === 0 && preview.live_chunks > 0 && (
              <p className="m-0 rounded-xl border border-status-red-line p-3 text-status-red">
                No intake data is published for this university yet. After this, search has no
                content for it until you publish.
                {preview.new_staged_chunks > 0 &&
                  ` ${preview.new_staged_chunks} chunks are staged and waiting to publish.`}
              </p>
            )}

            <label className="flex items-start gap-2">
              <input
                type="checkbox"
                checked={includeRequirements}
                onChange={(e) => setIncludeRequirements(e.target.checked)}
              />
              <span>
                Also clear the university requirement values ({preview.requirement_values} set).
                Matching uses them to filter students.
              </span>
            </label>

            <label className="flex flex-col gap-1.5">
              <span>
                Type <strong>{universityName}</strong> to confirm
              </span>
              <input
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                className="h-10 rounded-lg border border-line bg-surface px-3 outline-none focus-visible:border-primary"
              />
            </label>
          </>
        )}

        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="h-9 cursor-pointer rounded-lg border border-line px-3 font-semibold"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={!preview || nothing || !nameMatches}
            onClick={() => onConfirm(typed, includeRequirements)}
            className="h-9 cursor-pointer rounded-lg border border-status-red-line px-3 font-semibold text-status-red disabled:cursor-default disabled:opacity-50"
          >
            Delete old data
          </button>
        </div>
      </div>
    </div>
  );
}
