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
        ? [["preview", preview(2340)], ["text_delta", { text: "Total ₹2,340. Place it?" }], ["done", { usage: { latency_ms: 1, llm_provider: "gemini", llm_model: "m", tool_calls: 1 } }]]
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
