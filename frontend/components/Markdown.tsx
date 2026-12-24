import { Fragment, type ReactNode } from "react";

/** Render Genie's light Markdown (paragraphs, - and 1. lists, **bold**) as React nodes; no raw HTML. */
export function Markdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const Tag = list.ordered ? "ol" : "ul";
    blocks.push(
      <Tag key={blocks.length} className={list.ordered ? "list-decimal space-y-1 pl-5" : "list-disc space-y-1 pl-5"}>
        {list.items.map((it, i) => (
          <li key={i}>{inline(it)}</li>
        ))}
      </Tag>,
    );
    list = null;
  };
  for (const para of text.split(/\n{2,}/)) {
    for (const line of para.split("\n")) {
      const m = /^\s*(?:([-*•])|(\d+)[.)])\s+(.*)$/.exec(line);
      if (m) {
        const ordered = Boolean(m[2]);
        if (!list || list.ordered !== ordered) {
          flush();
          list = { ordered, items: [] };
        }
        list.items.push(m[3]);
      } else if (line.trim()) {
        flush();
        blocks.push(<p key={blocks.length}>{inline(line)}</p>);
      }
    }
    flush();
  }
  return <div className="space-y-2.5 leading-relaxed">{blocks}</div>;
}

/** **bold** spans inside one line. */
function inline(s: string): ReactNode {
  return s.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? (
      <strong key={i} className="font-semibold">
        {part.slice(2, -2)}
      </strong>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}
