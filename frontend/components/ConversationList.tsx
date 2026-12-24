import { cx } from "@/lib/format";
import type { ConversationSummary } from "@/lib/types";
import { Button, Skeleton } from "./ui";

/** Past conversations, newest first, plus "New chat". */
export function ConversationList({
  items,
  activeId,
  onOpen,
  onNew,
}: {
  items: ConversationSummary[] | null;
  activeId: string | null;
  onOpen: (id: string) => void;
  onNew: () => void;
}) {
  return (
    <div className="flex h-full flex-col">
      <div className="p-3">
        <Button variant="secondary" className="w-full" onClick={onNew}>
          New chat
        </Button>
      </div>
      <nav aria-label="Conversations" className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {items === null ? (
          <div className="space-y-2 px-1">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-9 w-full" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <p className="px-3 py-2 text-sm text-muted">Your chats will show up here.</p>
        ) : (
          <ul className="space-y-0.5">
            {items.map((c) => (
              <li key={c.id}>
                <button
                  type="button"
                  onClick={() => onOpen(c.id)}
                  aria-current={c.id === activeId ? "true" : undefined}
                  className={cx(
                    "w-full truncate rounded-md px-3 py-2 text-left text-sm transition-colors",
                    c.id === activeId ? "bg-sand font-medium text-ink" : "text-ink-soft hover:bg-sand/70",
                  )}
                >
                  {c.title || "New chat"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </nav>
    </div>
  );
}
