import { TriangleAlert } from "lucide-react";
import type * as React from "react";

export type RejectedLine = { line: string; reason: string };

/** Instruction lines that screening turned down, each with its reason (contracts.md §6.1). */
export function RejectedLines({ lines, children }: { lines: RejectedLine[]; children?: React.ReactNode }) {
  if (lines.length === 0) return null;
  return (
    <div role="alert" className="flex flex-col gap-2 rounded-lg border border-live/40 bg-live-soft px-3 py-2.5 text-sm text-live-text">
      <p className="flex items-center gap-1.5 font-semibold">
        <TriangleAlert aria-hidden className="size-4" /> {lines.length === 1 ? "This line wasn't saved" : "These lines weren't saved"}
      </p>
      <ul className="flex flex-col gap-1.5">
        {lines.map((r, i) => (
          <li key={i}>
            <span className="font-medium">&ldquo;{r.line}&rdquo;</span>
            <span className="block text-[13px]">{r.reason}</span>
          </li>
        ))}
      </ul>
      {children}
    </div>
  );
}
