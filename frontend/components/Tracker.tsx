"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, handleUnauthorized } from "@/lib/api";
import { clock, cx, items, rupees, statusLabel } from "@/lib/format";
import { readSse } from "@/lib/sse";
import { ORDER_STEPS, type Order } from "@/lib/types";
import { Button, Notice } from "./ui";

const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);

/** Live order tracking (remount with key={order.id} for another order): 5-step timeline from /api/orders/{id}/stream, countdown and cancel. */
export function Tracker({ initial, onChange, compact = false }: { initial: Order; onChange?: (o: Order) => void; compact?: boolean }) {
  const [order, setOrder] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const now = useNow();

  const onChangeRef = useRef(onChange);
  useEffect(() => {
    onChangeRef.current = onChange;
  });
  /** Show a new order state and tell the parent. */
  const update = useCallback((next: Order) => {
    setOrder(next);
    onChangeRef.current?.(next);
  }, []);

  const terminal = TERMINAL.has(order.status);
  useEffect(() => {
    if (terminal) return;
    const ctl = new AbortController();
    let stopped = false;
    // The server ends a stream after a while; reconnect until the order is done.
    async function follow() {
      while (!stopped) {
        try {
          const res = await fetch(`/api/orders/${order.id}/stream`, { signal: ctl.signal, headers: { accept: "text/event-stream" } });
          if (res.status === 401) return void handleUnauthorized();
          if (!res.ok) throw new Error(String(res.status));
          for await (const ev of readSse(res)) {
            if (ev.event === "order") {
              const next = ev.data as Order;
              update(next);
              if (TERMINAL.has(next.status)) return;
            }
          }
        } catch {
          if (ctl.signal.aborted) return;
        }
        await new Promise((r) => setTimeout(r, 2000));
      }
    }
    void follow();
    return () => {
      stopped = true;
      ctl.abort();
    };
  }, [order.id, terminal, update]);

  async function cancel() {
    setCancelling(true);
    setError(null);
    try {
      update(await api<Order>(`/orders/${order.id}/cancel`, { method: "POST" }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not cancel. Please try again.");
    } finally {
      setCancelling(false);
    }
  }

  const reached = new Map(order.events.map((e) => [e.status, e.at]));
  const currentIndex = ORDER_STEPS.indexOf(order.status);
  const target = order.simulated_delivery_at ? new Date(order.simulated_delivery_at).getTime() : null;
  const left = target ? Math.max(0, Math.round((target - now) / 1000)) : null;

  return (
    <div className={cx("flex flex-col gap-4", !compact && "p-5")}>
      <div>
        <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-muted">Order {order.id.slice(0, 8)}</p>
        <h2 className="mt-1 font-display text-lg font-semibold leading-tight">{order.restaurant_name}</h2>
        <p className="text-sm text-muted">
          {items(order.items.reduce((n, i) => n + i.quantity, 0))} · {rupees(order.total)}
        </p>
      </div>

      {order.status === "CANCELLED" ? (
        <Notice tone="amber">This order was cancelled{order.cancelled_at ? ` at ${clock(order.cancelled_at)}` : ""}.</Notice>
      ) : (
        <div className="rounded-md border border-line bg-paper px-4 py-3" aria-live="polite">
          {order.status === "DELIVERED" ? (
            <p className="font-display text-xl font-semibold text-veg">Delivered. Enjoy!</p>
          ) : (
            <>
              <p className="text-sm text-muted">Arriving in</p>
              <p className="font-display text-3xl font-semibold tabular-nums" data-testid="eta-countdown">
                {left !== null ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : `${order.eta_minutes} min`}
              </p>
            </>
          )}
          {order.demo_time_compressed && (
            <p className="mt-1 text-xs text-muted">
              Demo time is compressed. The real estimate is {order.eta_minutes} min.
            </p>
          )}
        </div>
      )}

      <ol aria-label="Order progress" className="relative ml-1.5">
        {ORDER_STEPS.map((s, i) => {
          const done = reached.has(s);
          const current = order.status !== "CANCELLED" && i === currentIndex && !TERMINAL.has(order.status);
          return (
            <li key={s} className="relative flex gap-3 pb-4 last:pb-0" aria-current={current ? "step" : undefined}>
              {i < ORDER_STEPS.length - 1 && (
                <span aria-hidden className={cx("absolute left-[5px] top-3.5 h-full w-px", done && reached.has(ORDER_STEPS[i + 1]) ? "bg-veg" : "bg-line-strong")} />
              )}
              <span
                aria-hidden
                className={cx(
                  "relative mt-1 h-[11px] w-[11px] shrink-0 rounded-full border-2",
                  done ? "border-veg bg-veg" : "border-line-strong bg-paper",
                  current && "animate-pulse-soft",
                )}
              />
              <div className="flex flex-1 justify-between gap-2 text-sm">
                <span className={done ? "font-medium text-ink" : "text-muted"}>
                  {statusLabel(s)}
                  <span className="sr-only">{done ? " (done)" : " (not yet)"}</span>
                </span>
                {reached.get(s) && <span className="font-mono text-xs text-muted">{clock(reached.get(s)!)}</span>}
              </div>
            </li>
          );
        })}
      </ol>

      <p className="text-sm text-ink-soft">
        <span className="text-muted">To </span>
        {order.delivery_address}
      </p>
      {error && <Notice>{error}</Notice>}
      {order.can_cancel && (
        <Button variant="danger" onClick={cancel} disabled={cancelling}>
          {cancelling ? "Cancelling…" : "Cancel order"}
        </Button>
      )}
    </div>
  );
}

/** The current time, ticking every second (for the countdown). */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return now;
}
