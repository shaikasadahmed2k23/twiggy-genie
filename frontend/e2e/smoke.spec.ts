import { expect, test } from "@playwright/test";
import { cart, preview, signedIn, sse } from "./fixtures";

test("login sets the session and opens the chat", async ({ page, context }) => {
  await page.route("**/session/login", (route) =>
    route.fulfill({ json: { ok: true }, headers: { "set-cookie": "tg_session=test-token; Path=/; HttpOnly" } }),
  );
  await signedIn(context, page);
  await context.clearCookies();
  await page.goto("/login");
  await page.getByLabel("Email").fill("demo@twiggygenie.example.com");
  await page.getByLabel("Password").fill("genie-demo-2026");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByRole("button", { name: "kuch spicy veg, 300 ke andar" })).toBeVisible();
});

test("signed-out visitors are sent to login", async ({ page }) => {
  await page.goto("/chat");
  await expect(page).toHaveURL(/\/login\?next=%2Fchat/);
});

test("a streamed reply shows receipts and the order ticket; confirm sends 'Yes, place it'", async ({ page, context }) => {
  await signedIn(context, page);
  const sent: string[] = [];
  await page.route("**/api/chat", async (route) => {
    const body = route.request().postDataJSON() as { message: string };
    sent.push(body.message);
    const events: [string, unknown][] =
      sent.length === 1
        ? [
            ["conversation", { conversation_id: "c1", created: true, title: body.message }],
            ["tool_start", { name: "search_restaurants", args: { query: "veg biryani", max_price: 300 } }],
            ["tool_end", { name: "search_restaurants", ok: true, error_code: null, latency_ms: 412, summary: "3 restaurants in Hyderabad", blocked: false }],
            ["tool_start", { name: "add_to_cart", args: { dish_id: "D0099", quantity: 1 } }],
            ["tool_end", { name: "add_to_cart", ok: false, error_code: "ALLERGEN_CONFLICT", latency_ms: 2, summary: "ALLERGEN_CONFLICT: Blocked: this dish contains peanut.", blocked: true }],
            ["tool_start", { name: "add_to_cart", args: { dish_id: "D0084", quantity: 1 } }],
            ["tool_end", { name: "add_to_cart", ok: true, error_code: null, latency_ms: 380, summary: "1 items", blocked: false }],
            ["cart", cart],
            ["tool_start", { name: "preview_order", args: {} }],
            ["tool_end", { name: "preview_order", ok: true, error_code: null, latency_ms: 300, summary: "preview", blocked: false }],
            ["preview", preview()],
            ["text_delta", { text: "Here is your order. " }],
            ["text_delta", { text: "Shall I place it?" }],
            ["done", { conversation_id: "c1", reply: "", usage: { latency_ms: 14200, llm_provider: "gemini", llm_model: "gemini-2.5-flash", tool_calls: 4 } }],
          ]
        : [
            ["conversation", { conversation_id: "c1", created: false, title: "x" }],
            ["text_delta", { text: "Placing it now." }],
            ["done", { conversation_id: "c1", reply: "", usage: { latency_ms: 3000, llm_provider: "gemini", llm_model: "m", tool_calls: 0 } }],
          ];
    await route.fulfill({ status: 200, headers: { "content-type": "text/event-stream" }, body: sse(events) });
  });

  await page.goto("/chat");
  await page.getByLabel("Message Genie").fill("veg biryani under 300");
  await page.getByLabel("Message Genie").press("Enter");

  await expect(page.getByText("search_restaurants")).toBeVisible();
  await expect(page.getByText("Safety check")).toBeVisible();
  await expect(page.getByText("Blocked: this dish contains peanut.")).toBeVisible();
  const ticket = page.getByRole("region", { name: "Order ticket" });
  await expect(ticket).toBeVisible();
  await expect(ticket.getByTestId("ticket-total")).toHaveText("₹258");
  await expect(ticket.getByText("Road No. 12, Banjara Hills")).toBeVisible();
  await expect(page.getByText("4 tool calls · 14.2 s · gemini")).toBeVisible();

  await ticket.getByRole("button", { name: "Yes, place it" }).click();
  await expect.poll(() => sent).toEqual(["veg biryani under 300", "Yes, place it"]);
  await expect(page.getByText("Placing it now.")).toBeVisible();
});

test("high-value ticket asks for the amount on the second confirm", async ({ page, context }) => {
  await signedIn(context, page);
  const sent: string[] = [];
  await page.route("**/api/chat", async (route) => {
    sent.push((route.request().postDataJSON() as { message: string }).message);
    const events: [string, unknown][] =
      sent.length === 1
        ? [["cart", cart], ["preview", preview(2340)], ["text_delta", { text: "Total ₹2,340. Place it?" }], ["done", { usage: { latency_ms: 1, llm_provider: "gemini", llm_model: "m", tool_calls: 1 } }]]
        : [["text_delta", { text: "That is ₹2,340. Confirm again?" }], ["done", { usage: { latency_ms: 1, llm_provider: "gemini", llm_model: "m", tool_calls: 0 } }]];
    await route.fulfill({ headers: { "content-type": "text/event-stream" }, body: sse(events) });
  });
  await page.goto("/chat");
  await page.getByLabel("Message Genie").fill("order the party pack");
  await page.getByLabel("Message Genie").press("Enter");
  const ticket = page.getByRole("region", { name: "Order ticket" });
  await expect(ticket.getByText("a second time")).toBeVisible();
  await ticket.getByRole("button", { name: "Yes, place it" }).click();
  await ticket.getByRole("button", { name: "Yes, confirm ₹2,340" }).click();
  await expect.poll(() => sent).toEqual(["order the party pack", "Yes, place it", "Yes, confirm ₹2,340"]);
});

test("an older ticket shows 'Expired - cart changed' once the cart changes; footer counts the receipts", async ({ page, context }) => {
  await signedIn(context, page);
  const sent: string[] = [];
  const doubled = { ...cart, items: [{ ...cart.items[0], quantity: 2, line_total: 456 }], item_count: 2, subtotal: 456, total: 486 };
  await page.route("**/api/chat", async (route) => {
    sent.push((route.request().postDataJSON() as { message: string }).message);
    const events: [string, unknown][] =
      sent.length === 1
        ? [
            ["tool_start", { name: "add_to_cart", args: { dish_id: "D0084" } }],
            ["tool_end", { name: "add_to_cart", ok: true, error_code: null, latency_ms: 5, summary: "1 items", blocked: false }],
            ["cart", cart],
            ["tool_start", { name: "preview_order", args: {} }],
            ["tool_end", { name: "preview_order", ok: true, error_code: null, latency_ms: 5, summary: "preview", blocked: false }],
            ["preview", preview()],
            ["text_delta", { text: "Here it is." }],
            ["done", { usage: { latency_ms: 1000, llm_provider: "gemini", llm_model: "m", tool_calls: 1 } }],
          ]
        : [["cart", doubled], ["text_delta", { text: "Made it two." }], ["done", { usage: { latency_ms: 1, llm_provider: "gemini", llm_model: "m", tool_calls: 0 } }]];
    await route.fulfill({ headers: { "content-type": "text/event-stream" }, body: sse(events) });
  });
  await page.goto("/chat");
  await page.getByLabel("Message Genie").fill("veg biryani");
  await page.getByLabel("Message Genie").press("Enter");
  const ticket = page.getByRole("region", { name: "Order ticket" });
  await expect(ticket.getByRole("button", { name: "Yes, place it" })).toBeEnabled();
  await expect(page.getByText("2 tool calls · 1.0 s · gemini")).toBeVisible(); // two receipts, not usage's 1
  await page.getByLabel("Message Genie").fill("make it two");
  await page.getByLabel("Message Genie").press("Enter");
  await expect(ticket.getByText("Expired - cart changed")).toBeVisible();
  await expect(ticket.getByRole("button", { name: "Yes, place it" })).toBeDisabled();
});

test("an over-limit ticket says so and its button names the amount", async ({ page, context }) => {
  await signedIn(context, page);
  const sent: string[] = [];
  const over = { ...cart, items: [{ ...cart.items[0], quantity: 2, line_total: 456 }], item_count: 2, subtotal: 456, total: 486 };
  const ticketPreview = { ...preview(486), items: [{ ...preview().items[0], quantity: 2, line_total: 456 }],
    max_total: 300, limit: 300, over_limit: true };
  await page.route("**/api/chat", async (route) => {
    sent.push((route.request().postDataJSON() as { message: string }).message);
    const events: [string, unknown][] = [["cart", over], ["preview", ticketPreview], ["text_delta", { text: "Go ahead at Rs 486?" }],
      ["done", { usage: { latency_ms: 1, llm_provider: "gemini", llm_model: "m", tool_calls: 0 } }]];
    await route.fulfill({ headers: { "content-type": "text/event-stream" }, body: sse(events) });
  });
  await page.goto("/chat");
  await page.getByLabel("Message Genie").fill("veg biryani under 300");
  await page.getByLabel("Message Genie").press("Enter");
  const ticket = page.getByRole("region", { name: "Order ticket" });
  await expect(ticket.getByTestId("ticket-over-limit")).toHaveText("₹486 is above your ₹300 limit.");
  await ticket.getByRole("button", { name: "Yes, go ahead at Rs 486" }).click();
  await expect.poll(() => sent).toEqual(["veg biryani under 300", "Yes, go ahead at Rs 486"]);
});

test("LLM_UNAVAILABLE shows a friendly message and Try again resends", async ({ page, context }) => {
  await signedIn(context, page);
  const sent: string[] = [];
  await page.route("**/api/chat", async (route) => {
    sent.push((route.request().postDataJSON() as { message: string }).message);
    const events: [string, unknown][] =
      sent.length === 1
        ? [["error", { code: "LLM_UNAVAILABLE", message: "x" }]]
        : [["text_delta", { text: "Back now!" }], ["done", { usage: { latency_ms: 1, llm_provider: "groq", llm_model: "m", tool_calls: 0 } }]];
    await route.fulfill({ headers: { "content-type": "text/event-stream" }, body: sse(events) });
  });
  await page.goto("/chat");
  await page.getByRole("button", { name: "kuch spicy veg, 300 ke andar" }).click();
  await expect(page.getByText("Genie is busy right now")).toBeVisible();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("Back now!")).toBeVisible();
  expect(sent).toEqual(["kuch spicy veg, 300 ke andar", "kuch spicy veg, 300 ke andar"]);
  await expect(page.getByText("Genie is busy right now")).toHaveCount(0);
});

test("reopening an old chat redraws its order ticket and puts its order back in the tracker", async ({ page, context }) => {
  await signedIn(context, page);
  const now = new Date().toISOString();
  const order = {
    id: "o1-0000-4000-8000-000000000009", restaurant_id: "R004", restaurant_name: "Royal Corner 4", status: "PLACED",
    items: preview().items, subtotal: 228, delivery_fee: 30, total: 258, eta_minutes: 34, estimated_delivery_at: now,
    simulated_delivery_at: new Date(Date.now() + 240_000).toISOString(), demo_time_compressed: true,
    delivery_address: "Road No. 12, Banjara Hills", placed_at: now, cancelled_at: null, can_cancel: true,
    events: [{ status: "PLACED", at: now }],
  };
  await page.route("**/api/conversations", (route) =>
    route.fulfill({ json: [{ id: "c9", title: "veg biryani under 300", created_at: now, updated_at: now, turns: 2 }] }));
  const msg = (id: number, role: string, turn: number, content: Record<string, unknown>) =>
    ({ id, role, turn, content, created_at: now, latency_ms: role === "assistant" ? 9000 : null, llm_provider: "gemini" });
  await page.route("**/api/conversations/c9", (route) => route.fulfill({ json: { id: "c9", title: "veg biryani under 300", messages: [
    msg(1, "user", 0, { text: "veg biryani under 300" }),
    msg(2, "assistant", 0, { text: "Here is your order. Shall I place it?", reply: "Here is your order.", preview: preview() }),
    msg(3, "user", 1, { text: "Yes, place it" }),
    msg(4, "assistant", 1, { text: "Placed!", reply: "Placed!", order }),
  ] } }));
  await page.route(`**/api/orders/${order.id}`, (route) => route.fulfill({ json: order }));
  await page.route(`**/api/orders/${order.id}/stream`, (route) =>
    route.fulfill({ status: 200, headers: { "content-type": "text/event-stream" }, body: sse([["order", order]]) }));

  await page.goto("/chat");
  if (test.info().project.name === "mobile") await page.getByRole("button", { name: "Chats" }).click(); // the drawer
  await page.getByRole("button", { name: /veg biryani under 300/ }).filter({ visible: true }).click();

  const ticket = page.getByRole("region", { name: "Order ticket" });
  await expect(ticket).toBeVisible();
  await expect(ticket.getByTestId("ticket-total")).toHaveText("₹258");
  await expect(ticket.getByRole("button", { name: "Yes, place it" })).toHaveCount(0); // already placed
  await expect(page.getByText(/Order · Placed/).filter({ visible: true }).first()).toBeVisible(); // tab (desktop) or bar (mobile)
});
