import { allergenLabel, items, rupees } from "@/lib/format";
import type { Cart } from "@/lib/types";
import { Chip, Skeleton, Spice, VegMark } from "./ui";

/** The live cart: items, bill, budget warning and this session's extra allergens. */
export function CartPanel({ cart, profileAllergens }: { cart: Cart | null; profileAllergens: string[] }) {
  if (!cart) {
    return (
      <div className="space-y-3 p-5" aria-busy>
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-14 w-full" />
        <Skeleton className="h-14 w-full" />
      </div>
    );
  }
  const avoiding = [...new Set([...profileAllergens, ...cart.session_allergens])];
  return (
    <div className="flex flex-col gap-4 p-5" aria-live="polite">
      <div className="flex items-baseline justify-between">
        <h2 className="font-display text-lg font-semibold">Your cart</h2>
        {cart.item_count > 0 && <span className="text-sm text-muted">{items(cart.item_count)}</span>}
      </div>

      {cart.items.length === 0 ? (
        <div className="rounded-md border border-dashed border-line-strong px-4 py-8 text-center">
          <p className="font-medium">Nothing here yet</p>
          <p className="mt-1 text-sm text-muted">Ask Genie for something. Dishes appear here as they&rsquo;re added.</p>
        </div>
      ) : (
        <>
          <div>
            <p className="text-sm text-muted">From</p>
            <p className="font-medium">
              {cart.restaurant?.name}
              {cart.restaurant && !cart.restaurant.is_open && <span className="ml-2 text-sm text-danger">closed now</span>}
            </p>
          </div>
          <ul className="divide-y divide-line rounded-md border border-line bg-paper">
            {cart.items.map((it) => (
              <li key={it.dish_id} className="flex gap-2.5 px-3 py-2.5">
                <span className="mt-1">
                  <VegMark type={it.veg_type} />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-[15px] leading-snug">{it.name}</p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    <Spice level={it.spice_level} />
                    {it.allergens.map((a) => (
                      <Chip key={a}>{allergenLabel(a)}</Chip>
                    ))}
                  </div>
                </div>
                <div className="text-right font-mono text-sm">
                  <div>{rupees(it.line_total)}</div>
                  <div className="text-xs text-muted">
                    {it.quantity} × {rupees(it.unit_price)}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <dl className="space-y-1 font-mono text-sm">
            <div className="flex justify-between">
              <dt className="text-muted">Subtotal</dt>
              <dd>{rupees(cart.subtotal)}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-muted">Delivery fee</dt>
              <dd>{rupees(cart.delivery_fee)}</dd>
            </div>
            <div className="flex items-baseline justify-between pt-1 font-sans">
              <dt className="font-semibold">Total</dt>
              <dd className="font-display text-xl font-semibold">{rupees(cart.total)}</dd>
            </div>
          </dl>
          {cart.eta_minutes !== null && <p className="text-sm text-muted">Arrives in about {cart.eta_minutes} min</p>}
          {cart.over_budget && (
            <p role="status" className="rounded-md border border-amber-line bg-amber-soft px-3 py-2 text-sm text-amber-ink">
              {rupees(cart.total - cart.budget)} over your {rupees(cart.budget)} budget
            </p>
          )}
        </>
      )}

      {avoiding.length > 0 && (
        <div>
          <p className="mb-1.5 text-xs font-medium uppercase tracking-wider text-muted">Always avoiding</p>
          <div className="flex flex-wrap gap-1.5">
            {avoiding.map((a) => (
              <Chip key={a} tone={cart.session_allergens.includes(a) && !profileAllergens.includes(a) ? "amber" : "neutral"}>
                No {allergenLabel(a).toLowerCase()}
                {cart.session_allergens.includes(a) && !profileAllergens.includes(a) && <span className="sr-only"> (said in this chat)</span>}
              </Chip>
            ))}
          </div>
          {cart.session_allergens.some((a) => !profileAllergens.includes(a)) && (
            <p className="mt-1.5 text-xs text-muted">Highlighted ones you mentioned in this chat.</p>
          )}
        </div>
      )}
    </div>
  );
}
