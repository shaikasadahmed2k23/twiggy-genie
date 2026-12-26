"use client";

import { confirmText } from "@/lib/chat";
import { rupees } from "@/lib/format";
import type { Preview } from "@/lib/types";
import { Button, Notice } from "./ui";

export type TicketStage = "confirm" | "confirm-amount" | "placed" | "stale" | "inactive";

/** The order preview as a ticket: items, bill, ETA, address and the confirm buttons. */
export function OrderTicket({
  preview,
  stage,
  busy,
  onSend,
  onChange,
}: {
  preview: Preview;
  stage: TicketStage;
  busy: boolean;
  onSend: (text: string) => void;
  onChange: () => void;
}) {
  const hv = preview.requires_high_value_ack;
  const amountText = `Yes, confirm ${rupees(preview.total)}`;
  const firstText = confirmText(preview);
  return (
    <section aria-label="Order ticket" className="max-w-md rounded-lg border border-line-strong bg-paper">
      <div className="px-5 pb-3 pt-4">
        <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-muted">Order ticket</p>
        <h3 className="mt-1 font-display text-xl font-semibold leading-tight">{preview.restaurant.name}</h3>
      </div>
      <div className="dashed mx-5" />
      <ul className="space-y-1.5 px-5 py-3 text-[15px]">
        {preview.items.map((it) => (
          <li key={it.dish_id} className="flex gap-3">
            <span className="w-7 shrink-0 font-mono text-sm text-muted">{it.quantity}×</span>
            <span className="flex-1">{it.name}</span>
            <span className="font-mono text-sm">{rupees(it.line_total)}</span>
          </li>
        ))}
      </ul>
      <div className="dashed mx-5" />
      <dl className="space-y-1 px-5 py-3 font-mono text-sm">
        <Row label="Subtotal" value={rupees(preview.subtotal)} />
        <Row label="Delivery fee" value={rupees(preview.delivery_fee)} />
        <div className="flex items-baseline justify-between pt-1.5 font-sans">
          <dt className="font-semibold">Total</dt>
          <dd className="font-display text-2xl font-semibold" data-testid="ticket-total">
            {rupees(preview.total)}
          </dd>
        </div>
      </dl>
      <div className="dashed mx-5" />
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 px-5 py-3 text-sm">
        <dt className="text-muted">Arrives in</dt>
        <dd>about {preview.eta_minutes} min</dd>
        <dt className="text-muted">Deliver to</dt>
        <dd>{preview.delivery_address || "Your profile address"}</dd>
      </dl>
      <div className="space-y-2 px-5 pb-4">
        {hv && (
          <Notice tone="amber">
            This order is over {rupees(preview.high_value_threshold)}. Genie will ask you to confirm{" "}
            <strong>{rupees(preview.total)}</strong> a second time.
          </Notice>
        )}
        {preview.over_limit && preview.limit != null ? (
          <p className="text-sm font-medium text-amber-ink" data-testid="ticket-over-limit">
            {rupees(preview.total)} is above your {rupees(preview.limit)} limit.
          </p>
        ) : (
          preview.over_budget && (
            <p className="text-sm text-amber-ink">
              {rupees(preview.total - preview.budget)} over your {rupees(preview.budget)} budget.
            </p>
          )
        )}
      </div>
      <div className="flex flex-wrap gap-2 border-t border-line px-5 py-3">
        {stage === "confirm" && (
          <>
            <Button onClick={() => onSend(firstText)} disabled={busy}>
              {firstText}
            </Button>
            <Button variant="secondary" onClick={onChange} disabled={busy}>
              Change something
            </Button>
          </>
        )}
        {stage === "confirm-amount" && (
          <>
            <Button onClick={() => onSend(amountText)} disabled={busy}>
              {amountText}
            </Button>
            <Button variant="secondary" onClick={onChange} disabled={busy}>
              Change something
            </Button>
          </>
        )}
        {stage === "placed" && <p className="text-sm font-medium text-veg">Order placed. Track it in the panel.</p>}
        {stage === "stale" && (
          <>
            <Button disabled aria-describedby={`stale-${preview.confirmation_id}`}>
              {firstText}
            </Button>
            <p id={`stale-${preview.confirmation_id}`} className="self-center text-sm font-medium text-muted">
              Expired - cart changed
            </p>
          </>
        )}
        {stage === "inactive" && <p className="text-sm text-muted">This ticket has expired. Ask Genie to preview again.</p>}
      </div>
    </section>
  );
}

/** One label/value line of the bill. */
function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between">
      <dt className="text-muted">{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}
