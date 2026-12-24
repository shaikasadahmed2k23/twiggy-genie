"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { cx, dateTime, items, rupees, statusLabel } from "@/lib/format";
import type { Order, OrderSummary } from "@/lib/types";
import { AppHeader } from "./AppHeader";
import { Tracker } from "./Tracker";
import { Notice, Skeleton } from "./ui";

const STATUS_TONE: Record<string, string> = {
  DELIVERED: "text-veg",
  CANCELLED: "text-muted line-through",
};

/** Order history, newest first. */
export function OrdersList() {
  const [orders, setOrders] = useState<OrderSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<{ orders: OrderSummary[] }>("/orders")
      .then((r) => setOrders(r.orders))
      .catch((e: unknown) => setError(e instanceof ApiError ? e.message : "Could not load your orders."));
  }, []);
  return (
    <Page title="Your orders">
      {error ? (
        <Notice>{error}</Notice>
      ) : orders === null ? (
        <div className="space-y-2" aria-busy>
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[72px] w-full" />
          ))}
        </div>
      ) : orders.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line-strong px-6 py-12 text-center">
          <p className="font-display text-xl font-semibold">No orders yet</p>
          <p className="mt-1 text-ink-soft">Tell Genie what you feel like eating and your orders will show up here.</p>
          <Link href="/chat" className="mt-5 inline-flex h-10 items-center rounded-md bg-accent px-4 font-medium text-white hover:bg-accent-deep">
            Chat with Genie
          </Link>
        </div>
      ) : (
        <ul className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-paper">
          {orders.map((o) => (
            <li key={o.id}>
              <Link href={`/orders/${o.id}`} className="flex items-center gap-4 px-4 py-3.5 hover:bg-sand/50">
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium">{o.restaurant_name}</p>
                  <p className="text-sm text-muted">
                    {dateTime(o.placed_at)} · {items(o.item_count)}
                  </p>
                </div>
                <div className="text-right">
                  <p className="font-mono">{rupees(o.total)}</p>
                  <p className={cx("text-sm font-medium", STATUS_TONE[o.status] ?? "text-accent-deep")}>{statusLabel(o.status)}</p>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Page>
  );
}

/** One order: items, bill and live tracking. */
export function OrderDetail({ id }: { id: string }) {
  const [order, setOrder] = useState<Order | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Order>(`/orders/${id}`)
      .then(setOrder)
      .catch((e: unknown) => setError(e instanceof ApiError && e.code === "NOT_FOUND" ? "We couldn't find that order." : "Could not load this order."));
  }, [id]);
  return (
    <Page title="Order details" back>
      {error ? (
        <Notice>{error}</Notice>
      ) : !order ? (
        <Skeleton className="h-80 w-full" />
      ) : (
        <div className="grid gap-6 md:grid-cols-[1fr_320px]">
          <section className="rounded-lg border border-line bg-paper p-5" aria-label="Bill">
            <p className="text-sm text-muted">Placed {dateTime(order.placed_at)}</p>
            <ul className="mt-4 space-y-1.5">
              {order.items.map((it) => (
                <li key={it.dish_id} className="flex gap-3">
                  <span className="w-7 font-mono text-sm text-muted">{it.quantity}×</span>
                  <span className="flex-1">{it.name}</span>
                  <span className="font-mono text-sm">{rupees(it.line_total)}</span>
                </li>
              ))}
            </ul>
            <div className="dashed my-4" />
            <dl className="space-y-1 font-mono text-sm">
              <div className="flex justify-between">
                <dt className="text-muted">Subtotal</dt>
                <dd>{rupees(order.subtotal)}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-muted">Delivery fee</dt>
                <dd>{rupees(order.delivery_fee)}</dd>
              </div>
              <div className="flex items-baseline justify-between pt-1 font-sans">
                <dt className="font-semibold">Total</dt>
                <dd className="font-display text-2xl font-semibold">{rupees(order.total)}</dd>
              </div>
            </dl>
          </section>
          <section className="rounded-lg border border-line bg-cream p-5" aria-label="Tracking">
            <Tracker key={order.id} initial={order} compact />
          </section>
        </div>
      )}
    </Page>
  );
}

/** Shared page frame for orders and settings. */
export function Page({ title, back, children }: { title: string; back?: boolean; children: React.ReactNode }) {
  return (
    <div className="min-h-screen">
      <AppHeader />
      <main className="mx-auto max-w-4xl px-4 py-8 sm:px-6">
        {back && (
          <Link href="/orders" className="text-sm text-ink-soft underline-offset-4 hover:underline">
            ← All orders
          </Link>
        )}
        <h1 className="mb-6 mt-1 font-display text-3xl font-semibold tracking-tight">{title}</h1>
        {children}
      </main>
    </div>
  );
}
