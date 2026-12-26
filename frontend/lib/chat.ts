/** Chat turn model: how SSE events and stored messages become what the chat shows. */
import { rupeesText } from "./format";
import type { Cart, ChatMessage, Order, Preview, TurnUsage } from "./types";

export type ToolStatus = "pending" | "ok" | "blocked" | "error";

export interface ToolBlock {
  kind: "tool";
  key: string;
  name: string;
  args: Record<string, unknown>;
  status: ToolStatus;
  latencyMs?: number;
  summary?: string;
  errorCode?: string | null;
  result?: unknown;
}

export interface TextBlock {
  kind: "text";
  key: string;
  text: string;
}

export type Block = ToolBlock | TextBlock;

export interface Turn {
  id: string;
  userText: string;
  blocks: Block[];
  preview?: Preview;
  order?: Order;
  state: "streaming" | "done" | "error";
  error?: { code: string; message: string };
  usage?: TurnUsage;
}

/** The exact text the order ticket's first confirm button sends. */
export const CONFIRM_TEXT = "Yes, place it";

/** The first confirm button's text: over a stated limit or budget it names the amount, so the yes
 * answers Genie's "Go ahead at Rs X?" (the server-side gate checks the amount equals the total). */
export function confirmText(preview: Preview): string {
  return preview.over_limit ? `Yes, go ahead at ${rupeesText(preview.total)}` : CONFIRM_TEXT;
}

/** Whether the live cart still holds exactly what a preview showed (same restaurant, dishes, quantities). */
export function cartMatches(preview: Preview, cart: Cart | null): boolean {
  if (!cart) return true; // not loaded yet: nothing to compare
  const lines = (items: { dish_id: string; quantity: number }[]) =>
    items.map((i) => `${i.dish_id}:${i.quantity}`).sort().join(",");
  return cart.restaurant?.id === preview.restaurant.id && lines(cart.items) === lines(preview.items);
}

let seq = 0;
/** A unique key for React lists. */
export function key(prefix: string): string {
  seq += 1;
  return `${prefix}-${seq}`;
}

/** A new turn for a message the user just sent. */
export function newTurn(userText: string): Turn {
  return { id: key("turn"), userText, blocks: [], state: "streaming" };
}

/** Apply one Genie SSE event to a turn (pure). Cart/conversation events are handled by the page. */
export function applyEvent(turn: Turn, event: string, data: unknown): Turn {
  const d = (data ?? {}) as Record<string, unknown>;
  switch (event) {
    case "text_delta": {
      const text = String(d.text ?? "");
      const last = turn.blocks.at(-1);
      if (last?.kind === "text") {
        return { ...turn, blocks: [...turn.blocks.slice(0, -1), { ...last, text: last.text + text }] };
      }
      if (!text.trim()) return turn; // no empty paragraph between receipts
      return { ...turn, blocks: [...turn.blocks, { kind: "text", key: key("text"), text: text.replace(/^\s+/, "") }] };
    }
    case "tool_start":
      return {
        ...turn,
        blocks: [
          ...turn.blocks,
          { kind: "tool", key: key("tool"), name: String(d.name ?? "tool"), args: (d.args as Record<string, unknown>) ?? {}, status: "pending" },
        ],
      };
    case "tool_end": {
      const i = turn.blocks.findIndex((b) => b.kind === "tool" && b.status === "pending" && b.name === d.name);
      if (i === -1) return turn;
      const block = turn.blocks[i] as ToolBlock;
      const status: ToolStatus = d.blocked ? "blocked" : d.ok ? "ok" : "error";
      const done: ToolBlock = {
        ...block,
        status,
        latencyMs: Number(d.latency_ms ?? 0),
        summary: String(d.summary ?? ""),
        errorCode: (d.error_code as string | null) ?? null,
      };
      return { ...turn, blocks: turn.blocks.map((b, j) => (j === i ? done : b)) };
    }
    case "preview":
      return { ...turn, preview: data as Preview };
    case "order":
      return { ...turn, order: data as Order };
    case "done":
      return { ...turn, state: "done", usage: d.usage as TurnUsage };
    case "error":
      return {
        ...turn,
        state: "error",
        error: { code: String(d.code ?? "INTERNAL_ERROR"), message: String(d.message ?? "Something went wrong.") },
        blocks: settlePending(turn.blocks),
      };
    default:
      return turn;
  }
}

/** Any receipt still pending when a turn fails is shown as an error, not a forever-spinner. */
export function settlePending(blocks: Block[]): Block[] {
  return blocks.map((b) => (b.kind === "tool" && b.status === "pending" ? { ...b, status: "error" as const, summary: "No result" } : b));
}

/** Rebuild the turns of a stored conversation (receipts include the stored results). */
export function turnsFromHistory(messages: ChatMessage[]): Turn[] {
  const turns: Turn[] = [];
  for (const m of messages) {
    const c = m.content;
    if (m.role === "user") {
      turns.push({ id: `h-${m.id}`, userText: String(c.text ?? ""), blocks: [], state: "done" });
      continue;
    }
    const turn = turns.at(-1);
    if (!turn) continue;
    if (m.role === "tool") {
      turn.blocks.push({
        kind: "tool",
        key: `h-${m.id}`,
        name: String(c.name ?? "tool"),
        args: (c.args as Record<string, unknown>) ?? {},
        status: c.blocked ? "blocked" : c.ok ? "ok" : "error",
        latencyMs: Number(c.latency_ms ?? 0),
        summary: String(c.summary ?? ""),
        errorCode: (c.error_code as string | null) ?? null,
        result: c.result,
      });
    } else if (Array.isArray(c.tool_calls)) {
      if (typeof c.text === "string" && c.text.trim()) turn.blocks.push({ kind: "text", key: `h-${m.id}`, text: c.text.trim() });
    } else {
      const text = String(c.text ?? c.reply ?? "").trim();
      if (text) turn.blocks.push({ kind: "text", key: `h-${m.id}`, text });
      // Stored with the turn's final message, so the ticket is redrawn as it was.
      if (c.preview && typeof c.preview === "object") turn.preview = c.preview as Preview;
      if (c.order && typeof c.order === "object") turn.order = c.order as Order;
      if (typeof c.error === "string") {
        turn.state = "error";
        turn.error = { code: c.error, message: errorMessage(c.error) };
      }
      turn.usage = {
        latency_ms: m.latency_ms ?? 0,
        llm_provider: m.llm_provider ?? "",
        llm_model: "",
        tool_calls: turn.blocks.filter((b) => b.kind === "tool").length,
      };
    }
  }
  return turns;
}

/** Friendly text for an error code shown inline in the chat. */
export function errorMessage(code: string): string {
  if (code === "LLM_UNAVAILABLE") return "Genie is busy right now and couldn't answer. Give it a few seconds and try again.";
  return "Something went wrong on our side. Please try again.";
}

/** Human label for what a tool is doing (shown while it runs). */
export const TOOL_LABELS: Record<string, string> = {
  search_restaurants: "Searching restaurants",
  get_menu: "Reading the menu",
  add_to_cart: "Updating your cart",
  view_cart: "Checking your cart",
  preview_order: "Preparing your order ticket",
  place_order: "Placing your order",
  track_order: "Checking your order",
  cancel_order: "Cancelling your order",
};

/** The two or three arguments worth showing on a receipt's one line. */
export function keyArgs(name: string, args: Record<string, unknown>): string {
  const parts: string[] = [];
  const a = args;
  const push = (v: unknown, fmt?: (x: string) => string) => {
    if (v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0)) return;
    const s = Array.isArray(v) ? v.join(", ") : String(v);
    parts.push(fmt ? fmt(s) : s);
  };
  switch (name) {
    case "search_restaurants":
      push(a.query);
      push(a.cuisine);
      push(a.max_price, (s) => `≤₹${s}`);
      push(a.city);
      push(a.exclude_allergens, (s) => `no ${s}`);
      break;
    case "get_menu":
      push(a.restaurant_id);
      break;
    case "add_to_cart":
      push(a.dish_id);
      push(a.quantity, (s) => `×${s}`);
      if (a.mode === "set") parts.push("set");
      if (a.replace_cart) parts.push("replace cart");
      break;
    case "place_order":
      push(a.confirmation_id, (s) => s.slice(0, 8));
      if (a.confirm_high_value) parts.push("high value ack");
      break;
    case "track_order":
    case "cancel_order":
      push(a.order_id, (s) => s.slice(0, 8));
      break;
    default:
      for (const v of Object.values(a).slice(0, 3)) if (typeof v !== "object") push(v);
  }
  return parts.join(" · ");
}
