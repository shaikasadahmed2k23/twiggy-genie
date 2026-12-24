import type { BrowserContext, Page, Route } from "@playwright/test";

export const profile = {
  user_id: "u1", email: "demo@example.com", name: "Demo Diner", is_eval_user: false, diet: "veg",
  allergens: ["peanut"], city: "Hyderabad", address_line: "Road No. 12, Banjara Hills", lat: null, lng: null,
  default_budget: 500, updated_at: "2026-12-24T10:00:00Z",
};

export const emptyCart = {
  restaurant: null, items: [], item_count: 0, subtotal: 0, delivery_fee: 0, total: 0, eta_minutes: null,
  budget: 500, over_budget: false, session_allergens: [],
};

export const cart = {
  ...emptyCart,
  restaurant: { id: "R004", name: "Royal Corner 4", is_open: true },
  items: [{ dish_id: "D0084", name: "Veg Dum Biryani (Special)", unit_price: 228, quantity: 1, line_total: 228,
    veg_type: "veg", spice_level: 3, allergens: ["tree_nut"], prep_minutes: 15 }],
  item_count: 1, subtotal: 228, delivery_fee: 30, total: 258, eta_minutes: 34,
};

export function preview(total = 258) {
  return {
    confirmation_id: "6f1c2a8e-0000-4000-8000-000000000001",
    restaurant: { id: "R004", name: "Royal Corner 4", is_open: true },
    items: [{ dish_id: "D0084", name: "Veg Dum Biryani (Special)", unit_price: 228, quantity: 1, line_total: total - 30 }],
    subtotal: total - 30, delivery_fee: 30, total, eta_minutes: 34, requires_high_value_ack: total > 2000,
    high_value_threshold: 2000, delivery_address: "Road No. 12, Banjara Hills", budget: 500, over_budget: total > 500,
    session_allergens: [], expires_at: new Date(Date.now() + 600_000).toISOString(),
  };
}

/** Build an SSE body from [event, data] pairs. */
export function sse(events: [string, unknown][]): string {
  return events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
}

/** A signed-in browser: the session cookie plus mocked read endpoints. */
export async function signedIn(context: BrowserContext, page: Page): Promise<void> {
  await context.addCookies([{ name: "tg_session", value: "test-token", domain: "localhost", path: "/" }]);
  const json = (body: unknown) => (route: Route) => route.fulfill({ json: body });
  await page.route("**/api/profile", json(profile));
  await page.route("**/api/cart", json(emptyCart));
  await page.route("**/api/conversations", json([]));
  await page.route("**/api/orders", json({ orders: [] }));
  await page.route("**/api/suggestions", json({
    city: "Hyderabad",
    suggestions: [
      { text: "Veg Dum Biryani under ₹300", kind: "dish" },
      { text: "kuch spicy veg, 300 ke andar", kind: "spicy" },
      { text: "Best South Indian near me", kind: "cuisine" },
      { text: "Masala Dosa for two", kind: "sharing" },
    ],
  }));
}
