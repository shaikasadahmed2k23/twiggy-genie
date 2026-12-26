"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, handleUnauthorized, toApiError } from "@/lib/api";
import { applyEvent, cartMatches, confirmText, errorMessage, newTurn, settlePending, turnsFromHistory, type Block, type ToolBlock, type Turn } from "@/lib/chat";
import { cx, items, rupees, seconds, statusLabel } from "@/lib/format";
import { readSse } from "@/lib/sse";
import type { Cart, ConversationDetail, ConversationSummary, Order, OrderList, Profile } from "@/lib/types";
import { AppHeader } from "./AppHeader";
import { CartPanel } from "./CartPanel";
import { Composer, type ComposerHandle } from "./Composer";
import { ConversationList } from "./ConversationList";
import { Markdown } from "./Markdown";
import { OrderTicket, type TicketStage } from "./OrderTicket";
import { Receipt } from "./Receipt";
import { Suggestions } from "./Suggestions";
import { Tracker } from "./Tracker";
import { Button, Monogram, Notice, Skeleton, TypingDots } from "./ui";

const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);

/** The /chat page: conversation list, streamed chat with receipts and tickets, live cart and tracker. */
export function ChatApp() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [order, setOrder] = useState<Order | null>(null);
  const [panel, setPanel] = useState<"cart" | "order">("cart");
  const [drawer, setDrawer] = useState(false);
  const [sheet, setSheet] = useState(false);
  const composer = useRef<ComposerHandle>(null);
  const conversationRef = useRef<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  // First load: profile, cart, chats, and a still-running order to keep tracking.
  useEffect(() => {
    api<Profile>("/profile").then(setProfile).catch(() => undefined);
    api<Cart>("/cart").then(setCart).catch(() => undefined);
    api<ConversationSummary[]>("/conversations").then(setConversations).catch(() => setConversations([]));
    api<OrderList>("/orders")
      .then(async (list) => {
        const latest = list.orders[0];
        if (latest && !TERMINAL.has(latest.status)) {
          setOrder(await api<Order>(`/orders/${latest.id}`));
          setPanel("order");
        }
      })
      .catch(() => undefined);
  }, []);

  // Keep the newest text in view while streaming, unless the user scrolled up to read.
  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [turns]);

  const send = useCallback(
    async (text: string, replace?: string) => {
      const message = text.trim();
      if (!message || busy) return;
      const turn = newTurn(message);
      setTurns((ts) => [...ts.filter((t) => t.id !== replace), turn]);
      setDraft("");
      setBusy(true);
      stick.current = true;
      const patch = (fn: (t: Turn) => Turn) => setTurns((ts) => ts.map((t) => (t.id === turn.id ? fn(t) : t)));
      const fail = (code: string, message: string) => patch((t) => applyEvent(t, "error", { code, message }));
      try {
        const res = await fetch("/api/chat", {
          method: "POST",
          headers: { "content-type": "application/json", accept: "text/event-stream" },
          body: JSON.stringify({ conversation_id: conversationRef.current, message }),
        });
        if (res.status === 401) {
          await handleUnauthorized();
          return;
        }
        if (!res.ok) {
          const err = await toApiError(res);
          fail(err.code, err.code === "LLM_UNAVAILABLE" ? errorMessage(err.code) : err.message);
          return;
        }
        let finished = false;
        for await (const ev of readSse(res)) {
          const data = ev.data as Record<string, unknown>;
          if (ev.event === "conversation") {
            const id = String(data.conversation_id);
            conversationRef.current = id;
            setActiveId(id);
            if (data.created) {
              const now = new Date().toISOString();
              setConversations((cs) => [
                { id, title: String(data.title ?? message), created_at: now, updated_at: now, turns: 1 },
                ...(cs ?? []).filter((c) => c.id !== id),
              ]);
            }
          } else if (ev.event === "cart") {
            const next = ev.data as Cart;
            setCart(next);
            if (next.items.length > 0) setPanel("cart");
          } else {
            if (ev.event === "order") {
              setOrder(ev.data as Order);
              setPanel("order");
            }
            if (ev.event === "done" || ev.event === "error") finished = true;
            if (ev.event === "error") {
              const code = String(data.code ?? "INTERNAL_ERROR");
              fail(code, errorMessage(code));
            } else {
              patch((t) => applyEvent(t, ev.event, ev.data));
            }
          }
        }
        if (!finished) fail("INTERNAL_ERROR", "The connection dropped. Genie may still have answered: reopen this chat to see it.");
      } catch {
        fail("INTERNAL_ERROR", "Could not reach Genie. Check your connection and try again.");
      } finally {
        setBusy(false);
        patch((t) => (t.state === "streaming" ? { ...t, state: "done", blocks: settlePending(t.blocks) } : t));
      }
    },
    [busy],
  );

  async function openConversation(id: string) {
    setDrawer(false);
    if (busy || id === activeId) return;
    setActiveId(id);
    conversationRef.current = id;
    setTurns([]);
    setLoadingConversation(true);
    try {
      const detail = await api<ConversationDetail>(`/conversations/${id}`);
      stick.current = true;
      const history = turnsFromHistory(detail.messages);
      setTurns(history);
      // This chat's latest order goes back in the tracker, with its status as of now.
      const last = history.findLast((t) => t.order)?.order;
      if (last) {
        api<Order>(`/orders/${last.id}`)
          .then((fresh) => {
            setOrder(fresh);
            setPanel("order");
          })
          .catch(() => undefined);
      }
    } catch {
      setTurns([]);
    } finally {
      setLoadingConversation(false);
    }
  }

  function newChat() {
    setDrawer(false);
    if (busy) return;
    setActiveId(null);
    conversationRef.current = null;
    setTurns([]);
    composer.current?.focus();
  }

  function changeSomething() {
    setDraft("I'd like to change something: ");
    composer.current?.focus();
  }

  const stages = ticketStages(turns, cart);
  const panelBody =
    order && panel === "order" ? (
      <Tracker key={order.id} initial={order} onChange={setOrder} />
    ) : (
      <CartPanel cart={cart} profileAllergens={profile?.allergens ?? []} />
    );
  const panelTabs = order ? (
    <div role="tablist" aria-label="Side panel" className="flex gap-1 border-b border-line px-4 pt-3">
      {(["cart", "order"] as const).map((p) => (
        <button
          key={p}
          role="tab"
          aria-selected={panel === p}
          onClick={() => setPanel(p)}
          className={cx(
            "-mb-px border-b-2 px-2.5 pb-2 text-sm font-medium",
            panel === p ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink",
          )}
        >
          {p === "cart" ? "Cart" : `Order · ${statusLabel(order.status)}`}
        </button>
      ))}
    </div>
  ) : null;

  return (
    <div className="flex h-dvh flex-col">
      <AppHeader>
        <button
          type="button"
          onClick={() => setDrawer(true)}
          className="rounded-md border border-line-strong px-2.5 py-1 text-sm font-medium lg:hidden"
        >
          Chats
        </button>
      </AppHeader>
      <h1 className="sr-only">Chat with Genie</h1>
      <div className="grid min-h-0 flex-1 lg:grid-cols-[260px_minmax(0,1fr)_340px]">
        <aside className="hidden min-h-0 border-r border-line lg:block" aria-label="Conversations">
          <ConversationList items={conversations} activeId={activeId} onOpen={openConversation} onNew={newChat} />
        </aside>

        <main className="flex min-h-0 flex-col">
          <div
            ref={scroller}
            onScroll={(e) => {
              const el = e.currentTarget;
              stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
            }}
            className="min-h-0 flex-1 overflow-y-auto"
          >
            <div className="mx-auto flex max-w-3xl flex-col gap-8 px-4 py-6 sm:px-6">
              {loadingConversation ? (
                <ConversationSkeleton />
              ) : turns.length === 0 ? (
                <EmptyState name={profile?.name} onPick={(t) => void send(t)} />
              ) : (
                turns.map((t, i) => (
                  <TurnView
                    key={t.id}
                    turn={t}
                    stage={stages.get(i)}
                    busy={busy}
                    onSend={(text) => void send(text)}
                    onRetry={() => void send(t.userText, t.id)}
                    onChange={changeSomething}
                    canRetry={i === turns.length - 1}
                  />
                ))
              )}
            </div>
          </div>
          <div className="mx-auto w-full max-w-3xl px-4 pb-4 sm:px-6">
            <MobileCartBar cart={cart} order={order} onOpen={() => setSheet(true)} />
            <Composer ref={composer} value={draft} onChange={setDraft} onSend={() => void send(draft)} busy={busy} />
            <p className="mt-1.5 hidden text-center text-xs text-muted sm:block">
              Enter to send · Shift+Enter for a new line · Genie only orders after you say yes
            </p>
          </div>
        </main>

        <aside className="hidden min-h-0 overflow-y-auto border-l border-line bg-cream lg:block" aria-label="Cart and order">
          <div className="sticky top-0">
            {panelTabs}
            {panelBody}
          </div>
        </aside>
      </div>

      {drawer && (
        <Overlay label="Conversations" side="left" onClose={() => setDrawer(false)}>
          <ConversationList items={conversations} activeId={activeId} onOpen={openConversation} onNew={newChat} />
        </Overlay>
      )}
      {sheet && (
        <Overlay label="Cart and order" side="bottom" onClose={() => setSheet(false)}>
          {panelTabs}
          {panelBody}
        </Overlay>
      )}
    </div>
  );
}

/** Which state each order ticket is in: only the newest preview of the cart as it is now can be
 * confirmed. An older ticket, or one whose cart changed since, is "stale" (its confirmation id would be
 * refused by the server anyway). */
function ticketStages(turns: Turn[], cart: Cart | null): Map<number, TicketStage> {
  const stages = new Map<number, TicketStage>();
  const previews = turns.flatMap((t, i) => (t.preview ? [i] : []));
  previews.forEach((i, n) => {
    const until = previews[n + 1] ?? turns.length;
    const later = turns.slice(i + 1, until);
    const preview = turns[i].preview!;
    if (later.some((t) => t.order)) stages.set(i, "placed");
    else if (n < previews.length - 1 || !cartMatches(preview, cart)) stages.set(i, "stale");
    else if (new Date(preview.expires_at).getTime() < Date.now()) stages.set(i, "inactive");
    else if (preview.requires_high_value_ack && later.some((t) => t.userText === confirmText(preview) && t.state === "done"))
      stages.set(i, "confirm-amount");
    else stages.set(i, "confirm");
  });
  return stages;
}

/** One exchange: the user's message, then Genie's streamed reply with receipts, ticket and footer. */
function TurnView({
  turn,
  stage,
  busy,
  onSend,
  onRetry,
  onChange,
  canRetry,
}: {
  turn: Turn;
  stage?: TicketStage;
  busy: boolean;
  onSend: (text: string) => void;
  onRetry: () => void;
  onChange: () => void;
  canRetry: boolean;
}) {
  const groups = groupBlocks(turn.blocks);
  const toolCount = turn.blocks.filter((b) => b.kind === "tool").length; // matches the receipts shown
  const last = turn.blocks.at(-1);
  const waiting = turn.state === "streaming" && !(last?.kind === "tool" && last.status === "pending");
  return (
    <article className="flex flex-col gap-4" aria-label="Message and reply">
      <div className="ml-auto max-w-[85%] whitespace-pre-wrap rounded-lg bg-sand px-4 py-2.5 text-[15px]">{turn.userText}</div>
      <div className="flex gap-3">
        <Monogram />
        <div className="flex min-w-0 flex-1 flex-col gap-3 text-[15px]">
          {groups.map((g) =>
            g.kind === "tools" ? <Receipt key={g.key} tools={g.tools} /> : <Markdown key={g.key} text={g.text} />,
          )}
          {waiting && (
            <div className="flex h-6 items-center gap-2 text-sm text-muted">
              <TypingDots label={turn.blocks.length === 0 ? "Genie is reading your message" : "Genie is thinking"} />
              <span>{turn.blocks.length === 0 ? "Reading your message" : "Thinking"}</span>
            </div>
          )}
          {turn.preview && stage && (
            <OrderTicket preview={turn.preview} stage={stage} busy={busy} onSend={onSend} onChange={onChange} />
          )}
          {turn.state === "error" && turn.error && (
            <Notice
              action={
                canRetry ? (
                  <Button size="sm" variant="secondary" onClick={onRetry} disabled={busy}>
                    Try again
                  </Button>
                ) : undefined
              }
            >
              {turn.error.message}
            </Notice>
          )}
          {turn.usage && turn.state === "done" && (
            <p className="text-xs text-muted">
              {toolCount} tool {toolCount === 1 ? "call" : "calls"} · {seconds(turn.usage.latency_ms)}
              {turn.usage.llm_provider && turn.usage.llm_provider !== "none" ? ` · ${turn.usage.llm_provider}` : ""}
            </p>
          )}
        </div>
      </div>
    </article>
  );
}

type Group = { kind: "tools"; key: string; tools: ToolBlock[] } | { kind: "text"; key: string; text: string };

/** Consecutive tool calls share one receipt; text stays in between. */
function groupBlocks(blocks: Block[]): Group[] {
  const groups: Group[] = [];
  for (const b of blocks) {
    const prev = groups.at(-1);
    if (b.kind === "tool") {
      if (prev?.kind === "tools") prev.tools.push(b);
      else groups.push({ kind: "tools", key: b.key, tools: [b] });
    } else {
      groups.push({ kind: "text", key: b.key, text: b.text });
    }
  }
  return groups;
}

/** A new chat: a greeting and four suggestions built for the user's city. */
function EmptyState({ name, onPick }: { name?: string; onPick: (t: string) => void }) {
  return (
    <div className="flex flex-col items-center gap-6 pt-[12vh] text-center">
      <Monogram size={44} />
      <div>
        <h2 className="font-display text-3xl font-semibold tracking-tight">
          {name ? `Hungry, ${name.split(" ")[0]}?` : "What are you craving?"}
        </h2>
        <p className="mt-2 text-ink-soft">Ask in your own words, English or Hinglish. Genie checks every dish for your diet and allergies.</p>
      </div>
      <Suggestions onPick={onPick} />
    </div>
  );
}

/** Placeholder while a stored conversation loads. */
function ConversationSkeleton() {
  return (
    <div className="space-y-8" aria-busy aria-label="Loading conversation">
      {[0, 1].map((i) => (
        <div key={i} className="space-y-3">
          <Skeleton className="ml-auto h-10 w-1/2" />
          <div className="flex gap-3">
            <Skeleton className="h-7 w-7 rounded-full" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-8 w-full" />
              <Skeleton className="h-4 w-4/5" />
              <Skeleton className="h-4 w-3/5" />
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

/** Mobile only: a bar above the composer that opens the cart / tracker sheet. */
function MobileCartBar({ cart, order, onOpen }: { cart: Cart | null; order: Order | null; onOpen: () => void }) {
  const activeOrder = order && !TERMINAL.has(order.status);
  if (!activeOrder && !(cart && cart.item_count > 0)) return null;
  return (
    <button
      type="button"
      onClick={onOpen}
      className="mb-2 flex w-full items-center justify-between rounded-md border border-line-strong bg-paper px-3 py-2 text-sm lg:hidden"
    >
      <span className="font-medium">
        {activeOrder ? `Order · ${statusLabel(order.status)}` : `Cart · ${items(cart!.item_count)}`}
      </span>
      <span className="font-mono">{activeOrder ? "Track" : rupees(cart!.total)}</span>
    </button>
  );
}

/** A modal drawer (left) or bottom sheet; Escape or the backdrop closes it. */
function Overlay({ label, side, onClose, children }: { label: string; side: "left" | "bottom"; onClose: () => void; children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    box.current?.focus();
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-40 lg:hidden">
      <button type="button" aria-label="Close" className="absolute inset-0 bg-ink/30" onClick={onClose} />
      <div
        ref={box}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        className={cx(
          "absolute overflow-y-auto bg-cream outline-none",
          side === "left" ? "inset-y-0 left-0 w-[82%] max-w-xs border-r border-line" : "inset-x-0 bottom-0 max-h-[85dvh] rounded-t-lg border-t border-line",
        )}
      >
        <div className="flex items-center justify-between border-b border-line px-4 py-2">
          <span className="text-sm font-medium">{label}</span>
          <Button size="sm" variant="ghost" onClick={onClose}>
            Close
          </Button>
        </div>
        {children}
      </div>
    </div>
  );
}
