"use client";

import { useId, useState } from "react";
import { keyArgs, TOOL_LABELS, type ToolBlock } from "@/lib/chat";
import { cx, seconds } from "@/lib/format";
import { Chip, TypingDots } from "./ui";

const STATUS_TEXT = { pending: "running", ok: "ok", blocked: "blocked", error: "error" } as const;
const STATUS_TONE = { pending: "text-muted", ok: "text-veg", blocked: "text-amber-ink", error: "text-danger" } as const;

/** The tool-call trace of a turn: one monospace "receipt" with a dashed line between calls. */
export function Receipt({ tools }: { tools: ToolBlock[] }) {
  return (
    <div className="overflow-hidden rounded-md border border-dashed border-line-strong bg-cream font-mono text-xs text-ink-soft">
      {tools.map((t, i) => (
        <div key={t.key}>
          {i > 0 && <div className="dashed mx-3" />}
          <ReceiptRow tool={t} />
        </div>
      ))}
    </div>
  );
}

/** One tool call: name, key args, outcome and latency; click for the full args and result. */
function ReceiptRow({ tool }: { tool: ToolBlock }) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const args = keyArgs(tool.name, tool.args);
  const reason = tool.status === "blocked" || tool.status === "error" ? stripCode(tool.summary ?? "") : "";
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-controls={panel}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-sand/60"
      >
        <span aria-hidden className="w-3 text-muted">
          {open ? "−" : "+"}
        </span>
        <span className="font-semibold text-ink">{tool.name}</span>
        {args && <span className="min-w-0 flex-1 truncate">· {args}</span>}
        {!args && <span className="flex-1" />}
        {tool.status === "pending" ? (
          <span className="flex items-center gap-2 text-muted">
            <span className="hidden font-sans sm:inline">{TOOL_LABELS[tool.name] ?? "Working"}</span>
            <TypingDots label={TOOL_LABELS[tool.name] ?? "Working"} />
          </span>
        ) : (
          <span className={cx("shrink-0", STATUS_TONE[tool.status])}>
            {STATUS_TEXT[tool.status]}
            {tool.latencyMs !== undefined && <span className="text-muted"> · {seconds(tool.latencyMs)}</span>}
          </span>
        )}
      </button>
      {tool.status === "blocked" && (
        <div className="flex flex-wrap items-start gap-2 px-3 pb-2 pl-8 font-sans">
          <Chip tone="amber">Safety check</Chip>
          <span className="min-w-0 flex-1 text-[13px] leading-snug text-amber-ink">{reason || "Genie stopped this step."}</span>
        </div>
      )}
      {tool.status === "error" && reason && (
        <p className="px-3 pb-2 pl-8 font-sans text-[13px] leading-snug text-danger">{reason}</p>
      )}
      {open && (
        <div id={panel} className="space-y-2 border-t border-dashed border-line-strong px-3 py-2 pl-8">
          <Section title="args" value={tool.args} />
          {tool.result !== undefined ? (
            <Section title="result" value={tool.result} />
          ) : (
            tool.summary && <Section title="result" value={tool.summary} />
          )}
        </div>
      )}
    </div>
  );
}

/** A labelled JSON block inside an open receipt row. */
function Section({ title, value }: { title: string; value: unknown }) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div>
      <div className="mb-0.5 uppercase tracking-wider text-muted">{title}</div>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-ink-soft">{text}</pre>
    </div>
  );
}

/** "ALLERGEN_CONFLICT: Blocked: ..." -> "Blocked: ..." (the code is noise for people). */
function stripCode(summary: string): string {
  return summary.replace(/^[A-Z_]+:\s*/, "");
}
