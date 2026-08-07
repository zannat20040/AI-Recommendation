import { useEffect, useState } from "react";
import { api, type SectionCandidate } from "@/lib/api";
import { Tag } from "./Tag";
import type { RunFn } from "./types";

export function SectionReviewPanel({ id, pdfId, busy, run, onClose }: { id: string; pdfId: string; busy: boolean; run: RunFn; onClose: () => void }) {
  const [candidates, setCandidates] = useState<SectionCandidate[] | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  useEffect(() => {
    void review();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function review() {
    setLoading(true);
    setReviewError(null);
    setCandidates(null);
    setChosen(new Set());
    try {
      const { sections } = await api.listSections(id, pdfId);
      setCandidates(sections);
    } catch (exc) {
      setReviewError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }

  function toggle(index: number) {
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  return (
    <div className="rounded-badge border border-[#E9EDF5] bg-surface-subtle overflow-hidden">
      <div className="py-3 px-3.5 border-b border-[#EEF0F5] text-[12px] text-ink-faint">
        Heading-split candidates — pick the ones worth scraping.
      </div>
      <div className="max-h-60 overflow-y-auto">
        {reviewError && (
          <p className="py-2.5 px-3.5 text-[12px] text-status-red-tint">{reviewError}</p>
        )}
        {candidates && candidates.length === 0 && (
          <p className="py-2.5 px-3.5 text-[12px] text-ink-muted">
            No sections found in this PDF.
          </p>
        )}
        {candidates &&
          candidates.map((section) => (
            <label
              key={section.section_index}
              className="flex items-center gap-2.75 py-2.75 px-3.5 border-b border-[#F2F4F8] cursor-pointer hover:bg-[#F4F7FC]"
            >
              <input
                type="checkbox"
                aria-label={`select section ${section.section_index}`}
                checked={chosen.has(section.section_index)}
                disabled={section.already_selected}
                onChange={() => toggle(section.section_index)}
                className="h-3.75 w-3.75 accent-primary cursor-pointer"
              />
              <span className="flex-1 min-w-0 text-[12.5px] text-ink text-pretty">
                {section.heading ?? <em className="text-ink-muted">preamble</em>}
              </span>
              <span className="font-mono text-[11px] text-ink-subtle whitespace-nowrap">
                {section.char_count.toLocaleString()} chars
              </span>
              {section.suggested_data_type && <Tag>{section.suggested_data_type}</Tag>}
              {section.already_selected && <Tag tone="brand">selected</Tag>}
            </label>
          ))}
      </div>
      <div className="py-3 px-3.5">
        <button
          type="button"
          disabled={busy || loading || chosen.size === 0}
          onClick={() =>
            void run("Add sections", async () => {
              const result = await api.selectSections(id, pdfId, [...chosen]);
              setCandidates(null);
              setChosen(new Set());
              onClose();
              return result;
            })
          }
          className={`h-8.5 px-3.5 rounded-[7px] border-0 font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
            chosen.size > 0 ? "bg-navy-deep text-white" : "bg-[#EEF0F5] text-[#A7AEBC]"
          } ${busy || loading ? "opacity-50" : "opacity-100"}`}
        >
          Add {chosen.size} selected section{chosen.size === 1 ? "" : "s"}
        </button>
      </div>
    </div>
  );
}
