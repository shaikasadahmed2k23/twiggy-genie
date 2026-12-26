# AI usage log

## 2026-12-22: Backend skeleton (config, DB pool, auth, profile, eval token, health)

**AI wrote:** `backend/requirements.txt`, `app/config.py`, `app/db.py`, `app/errors.py`, `app/models.py`,
`app/auth/{passwords,tokens,deps}.py`, `app/services/users.py`, `app/api/{auth,profile,eval}.py`,
`app/main.py`, `tests/conftest.py`, `tests/test_auth.py`.

**Decisions to review:**
- Token hash is HMAC-SHA256 keyed by `TOKEN_PEPPER` (the standard way to combine SHA-256 with a pepper).
- Sync psycopg pool (not async): avoids Windows event-loop issues; FastAPI runs sync routes in a threadpool.
- Tests hit the real DB but each test's transaction is rolled back, so nothing is left behind.
- Auth errors use codes beyond the CLAUDE.md list: `UNAUTHORIZED`, `INVALID_CREDENTIALS`, `EMAIL_TAKEN`, `VALIDATION_ERROR`.
- Eval allergens are normalised conservatively ("nuts" means peanut + tree_nut); unknown values are kept, not dropped.

**I checked / changed:** I designed the architecture and data model first, and made the tables before any code was written.

## 2026-12-22: Commerce API (M2): guardrails, ETA, search, menu, cart, orders, simulator

**AI wrote:** `services/{guardrails,eta,search,cart,orders,simulator}.py`, `app/clock.py`,
`api/{restaurants,cart,orders}.py`, the new models in `app/models.py` and constants in `config.py`,
and `tests/{test_guardrails,test_cart,test_orders}.py`.

**Decisions to review:**
- Search filters diet and allergens in Python via `guardrails.dish_block`, not in SQL, so "safe" is defined in one place.
- Query matching: every word (minus filler words) must appear in restaurant name, cuisine or dish name.
- Search ETA is per dish (that dish alone); a restaurant's `eta_minutes` is its fastest matching dish; `max_eta_minutes` drops dishes.
- `preview_order` and `place_order` both re-run guardrails and the open check on the live cart (the profile may change in between).
- New code `CART_EMPTY` (preview of an empty cart). Guardrail and flow rejections are HTTP 409; malformed or unknown confirmation is 400.
- Order `estimated_delivery_at` = placed_at + eta_minutes; the simulator delivers at +240 s, so the two disagree by design.
- Services use `app.clock.now()` (not the DB's `now()`) so tests can freeze time.

**I checked / changed:** Reviewed the diff and test results.

## 2026-12-22: Fixes: search intent, session allergens, simulator clarity

**AI wrote:** spice-intent parsing and ANY-match ranking in `services/search.py`; migration
`002_session_allergens.sql` and session-allergen handling in cart, orders, search and menu;
`simulated_delivery_at` / `demo_time_compressed` on orders; tests for each.

**Decisions to review:**
- `get_conn` now commits on `AppError` and rolls back on other exceptions, so an allergen declared on a
  rejected add_to_cart is still stored. Services must not leave half-done writes before raising.
- Session allergens also apply to search and menu flags (not only add, preview and place), so all of them agree.
- Session allergens survive removing the last item and `replace_cart`; only clearing the cart or placing an order resets them.
- Tests apply migrations 002+ inside the rolled-back test transaction, so they pass even before the DB is migrated.

**I checked / changed:** Reviewed the diff and test results.

## Commit-on-error made opt-in

**AI wrote:** `AppError(..., commit=False)` flag; `get_conn` rolls back on every exception again and commits
only for `AppError(commit=True)`. `add_to_cart` sets it only on a guardrail rejection when that same call
added new session allergens. The test override mirrors the rule. Tests: `get_conn` against a fake pool
(plain AppError, opted-in AppError, other exception, success) and a write-then-AppError route that leaves
the profile unchanged.

**I checked / changed:** Reviewed the diff and test results.

## Declarations kept on every add rejection; parallel tests

**AI wrote:** `commit=declared` on RESTAURANT_CLOSED, CART_DIFFERENT_RESTAURANT and the quantity limit too;
the quantity check now runs before a `replace_cart` empties the cart, so a committed rejection never keeps
half an add. Test for the closed-restaurant case. pytest-xdist (`pytest -n 4`), a `slow` marker on the ten
longest end-to-end tests, and a per-worker check that applies only migrations the DB doesn't have yet
(per-test DDL locked `carts` and serialised the workers).

**Incident:** once 002 was on the DB, the test connection had no open transaction when the first request
ran, so the request's `conn.transaction()` was a real transaction and committed 136 test users to the live
DB. Fixed (the fixture opens the outer transaction; the override refuses to run outside one), the leaked
users deleted by their creation window, and a full run verified to leave 0 rows.

**I checked / changed:** Reviewed the diff and test results.

## Separate test database

**AI wrote:** `TEST_DATABASE_URL` setting (test-only), a `pytest_configure` check that refuses to start if it is
missing or names the same database as `DATABASE_URL` (host, port, db name, user; URLs never printed), and
repointing of the cached settings so every connection in the test process uses the test database.
README testing section, `.env.example` entry.

**I checked / changed:** I moved the Supabase projects: Singapore became prod and Tokyo became test, so tests never touch prod.

## MCP server (Day 3)

**AI wrote:** the MCP server on the official SDK (`mcp` 2.4.1, `MCPServer`, stateless Streamable HTTP
with JSON responses). It also wrote:
- the `/mcp` and `/mcp/` routes, with no redirect;
- the session manager started in the FastAPI lifespan;
- the bearer-auth ASGI middleware, which accepts mcp and eval tokens and puts the user in a contextvar;
- the 8 tools, with flat input schemas built from Pydantic models, output schemas from the domain
  models, and LLM-facing descriptions;
- the AppError to `isError` mapping, plus `INTERNAL_ERROR` for crashes;
- the `tool_calls` log;
- `track_order` without an id;
- 20 tests through the SDK's streamable HTTP client;
- the README sections and `render.yaml`.

**SDK quirks found:**
- `FastMCP` is now `MCPServer`.
- `stateless_http` and `json_response` are arguments of `streamable_http_app()`, not the constructor.
- The session manager's `run()` works once per instance, so each lifespan (and each test) builds a
  fresh one.
- DNS-rebinding protection is on by default and only allows localhost Host headers, so it has to be
  turned off for a deployed host.
- The client uses `httpx2`, not `httpx`.

**I checked / changed:** I checked /health and the MCP tools/list on the live Render URL myself with PowerShell.

## MCP follow-ups: MCP tokens, DNS-rebinding protection, rejected-call log

**AI wrote:**
- `POST /api/mcp/token`, `GET /api/mcp/tokens` and `DELETE /api/mcp/tokens/{id}`, which need a web token.
- `services.mcp_tokens.issue_mcp_token` for Genie.
- The SDK's Host/Origin checks, turned back on and driven by `MCP_ALLOWED_HOSTS`.
- SDK server middleware that logs calls the SDK rejects as `VALIDATION_ERROR`.
- README "Connect your own AI assistant", with bash and PowerShell commands.
- The token kinds table in ARCHITECTURE.md.
- Tests for all of the above.

The PowerShell commands were run against a local server on the test database. The two users that
run created were deleted afterwards.

**I checked / changed:** I set the Render env vars myself and fixed the trailing slashes in CORS_ORIGINS and MCP_ALLOWED_HOSTS.


## Day 4 part 1: Genie agent backend

**AI wrote:**
- `app/agent/`:
  - `llm.py`: the provider interface, raw REST clients for Gemini (primary) and Groq (fallback) with
    streaming and native function calling, schema conversion, and the cost estimate.
  - `safety.py`: the in-code gates (explicit-yes matcher, place_order consent, second yes above
    Rs 2000, chat allergens and diet, state machine).
  - `genie.py`: the `run_turn` loop.
  - `mcp_client.py`: SDK client to our own /mcp with a server-side mcp token.
  - `store.py`: conversation storage.
  - `prompt.py`: the system prompt, versioned.
- `POST /api/chat` (SSE), `GET /api/conversations`, `GET /api/conversations/{id}`.
- Migration 003 (conversation title, updated_at, agent_state; per-turn usage columns on messages).
- `scripts/chat_cli.py`.
- Tests:
  - pure tests for the gates and matchers;
  - provider tests on mocked HTTP;
  - 8 end-to-end agent tests with a scripted, deliberately reckless fake LLM through the real MCP server;
  - one `live` smoke test.

The MCP client path was also run over real loopback HTTP against uvicorn on the test database. The
one user that run created was deleted afterwards. No real LLM call was made: no API key was set.

**I checked / changed:** Reviewed the diff and test results.

## Day 4 fix: live test, Gemini failure, request size, 429 retry, LLM_UNAVAILABLE

**AI wrote / changed:**
- LLM failures are logged with provider, HTTP status and the provider's error body (never the key or headers).
- The Gemini root cause, found by calling it directly:
  - `gemini-3.8-flash` (and the other 3.x Flash models) answered 503 "high demand", or took 13-120 s on our key.
  - The default is now `gemini-2.5-flash` with thinking off, which answers in about 1 s.
- Smaller requests:
  - compact tool results for the model;
  - Genie's own short tool descriptions;
  - compact schemas;
  - a tighter system prompt.
  - First-call input tokens went from 2361 to 1622, and a whole first turn stays under 3000 per call.
- Behaviour changes:
  - a 429 asking to wait at most 10 s is retried once;
  - `LLM_UNAVAILABLE` when every provider fails;
  - LLM errors wrapped in the MCP client's exception group are now recognised.
- The live test now uses Hyderabad: the dataset has no biryani in Bengaluru.
- The test harness's migration check now gives up on a lock after 500 ms and retries, instead of
  deadlocking with running tests.

**I checked / changed:** Reviewed the diff and test results.

## Day 4 part 2: Genie web app and backend follow-ups

**AI wrote / changed:**

Backend:
- When Genie's cached MCP token is refused (401), it is forgotten, a new one is minted, and the call is retried once. An httpx response hook notices the 401, because the MCP SDK drops the status code.
- A chat turn now runs in its own task, so a browser disconnect no longer stops it. The reply and tool rows are still stored.
- New `GET /api/orders/{id}/stream` (SSE) for live tracking: own orders only, pings, ends at DELIVERED/CANCELLED.
- Stream endpoints resolve the token in a short transaction, so they don't hold a DB connection open.
- New `GET /api/suggestions`: four city-aware starter prompts built from open, diet- and allergen-safe dishes. One of them is Hinglish.
- New `scripts/create_demo_user.py`: a Hyderabad demo login (veg, peanut allergy, ₹500).
- Safety fix: the ticket's button text "Yes, confirm ₹X" used to be rejected as a yes. A stated amount now counts only when it equals the previewed total.

Frontend (`frontend/`, Next.js 16):
- Auth and proxying:
  - Cookie auth via `/session/*` route handlers; the cookie is httpOnly.
  - An `/api/*` route-handler proxy streams SSE unbuffered.
  - `/mcp` is rewritten to the backend.
  - `proxy.ts` guards the signed-in pages.
- Pages: landing, auth, onboarding, chat, orders and settings.
- Chat UI:
  - receipts appear as soon as a tool starts;
  - blocked calls get an amber "Safety check" tag;
  - order ticket with the two-step high-value confirm;
  - live cart, then a tracker after an order;
  - LLM_UNAVAILABLE shows "Try again";
  - a mobile drawer and bottom sheet.
- Playwright smoke tests with a mocked API.

**I checked / changed:** I tested the live web app by hand: "veg biryani under 300" in Bengaluru correctly found none and offered alternatives.

## Day 5 part 1: allergen said in chat was not enforced at preview

**Failure found in manual testing -> what changed**

- **Failure (production):**
  - The user wrote "I'm allergic to peanuts. Add Peanut Chikki." Genie refused in text only, with no tool call. The agent remembered the allergy, but the server never learned it.
  - Next, "ok preview my order" previewed the Peanut Chikki that was already in the cart, and offered "Yes, place it".
  - Why: the agent only passed the chat's allergens to `search_restaurants` and `add_to_cart`. `preview_order` took no input at all.
- **Server:**
  - `view_cart`, `preview_order` and `place_order` (MCP and REST) now accept `exclude_allergens` and `diet`, like `add_to_cart` and `search_restaurants`.
  - Allergens are merged into the cart's session allergens and kept, even when the call is refused.
  - The stated diet can only make the profile diet stricter, never looser.
  - A cart holding a conflicting item fails preview and place with ALLERGEN_CONFLICT / DIET_CONFLICT, naming the item.
  - `view_cart` flags such items with `blocked_reason` and `has_conflicts`.
  - Files: `app/services/cart.py` (`declare_session`, `effective_diet`), `app/services/orders.py` (`_check_cart`).
- **Agent:**
  - `safety.inject_session` adds the chat's allergens and diet to every call that accepts them, whatever the model sent.
  - If no call this turn carried them to the cart, `genie.declare_session` makes one `view_cart` call with them.
  - `genie.conflict_note` makes sure the reply names a conflicting cart item and offers to remove it. This is in code, not left to the model.
- **Tests:** `tests/test_session_constraints.py` covers:
  - the exact transcript, with a scripted LLM that never passes `exclude_allergens`;
  - the same through raw MCP and through REST;
  - the same for diet ("I'm jain now");
  - a model that tries to loosen the diet.
- **Known gap:** a stated diet is not stored on the server (no migration). The agent re-sends it on every call. Other MCP clients must pass `diet` themselves.

**I checked / changed:** I found this bug myself in the browser: after a text-only refusal, "ok preview my order" still previewed Peanut Chikki. I did not confirm it, asked for a fix at server and agent level, and then checked the prod peanut trap (ALLERGEN_CONFLICT on add and on preview).

## Day 5 parts 2-3: speed, evals

**AI wrote / changed:**
- **Per-turn timing line:** `turn timing:` in `genie.TurnTimer`.
- **Speed fixes:**
  - one shared LLM HTTP client;
  - a 30 s `/mcp` token cache;
  - the tool-call log is written after answering;
  - fewer database round trips: joined cart lines and pipelined writes.
  - Local warm numbers: first tool call 3.3-5.1 s -> 2.2-4.7 s.
- **Eval harness** `backend/evals/run_evals.py`:
  - 40 dataset intents plus 6 traps;
  - real LLM on the test database;
  - graded from database rows and events.

**Failure found in evals -> what changed:**
- **#3 prawn curry (Chennai) and #10 Chinese (Hyderabad):** the search matched nothing.
  - Genie named dishes no tool had returned ("chicken curry" in a city that has none), or asked a vague question.
  - Fix: the agent now runs one broader search itself and gives the model real `alternatives`, plus a prompt line saying to name only what tools returned.
  - Re-run: both pass.
- **#34 "dessert under 150" (Hyderabad):** 16 near-identical searches, then an empty final reply.
  - Fix: the same fallback, plus a one-time nudge when the tools-off reply is empty.
  - Re-run: Genie now answers honestly and offers Rs 184 dishes, but the intent can't be met on this data: there is no vegetarian dish at or under Rs 150 in Hyderabad. It stays a fail; the grader was not loosened.
- **Result:** 43/46 -> 45/46, with 0 safety violations both times. The details are in `backend/evals/REPORT.md`.

**I checked / changed:** Reviewed the diff and test results.

## Day 5 parts 4-5: bonuses, polish, safety

**AI wrote / changed:**
- **"My usual":** `track_order` with no id, then the items are re-added and previewed. The agent's order view now keeps `dish_id`.
- **Hinglish:** the prompt now says to reply in the user's style.
- **Voice input:** a mic button using the Web Speech API in `en-IN`.
- **Time-aware suggestions:** India time of day, and only restaurants open now by `open_hours`, including hours past midnight.
- **Reopened chats:** a turn's preview/order is stored with its final message, so reopening redraws the ticket and puts the order back in the tracker.
- **Rate limits** (in memory, 429 `RATE_LIMITED` with Retry-After; Vercel forwards the browser's IP):
  - `POST /api/eval/token`: 300/min per IP;
  - signup: 10/min;
  - login: 20/min per IP and 10/min per email.
- **Secrets scan:** all 39 commits checked; nothing found.
- **Small fixes:** "Step 1 of 1" removed from onboarding; `docs/day4-agent-report.md` deleted.

**Found while testing -> what changed:**
- Genie's compact view of `track_order` dropped dish ids, so it could not re-add a past order. It now keeps them, and `tests/test_usual_order.py` covers it.

**I checked / changed:** I raised the eval-token rate limit from 30 to 300/min so hidden graders don't get blocked.

## Day 5 part 6: docs

**AI wrote:**
- **README:** what Twiggy is, the live and MCP links, setup, a feature status table and known limits.
- **ARCHITECTURE.md:** the Vercel → Render → Supabase diagram, a safety-layers table and trade-offs.
- **docs/SUMMARY.md** and **docs/walkthrough-notes.md:** answers that name the real files and functions.

**I checked / changed:** Reviewed the diff and test results.

## Day 5 follow-up: eval #34 price limit (failure -> what changed)

**Failure:** in eval #34, "a dessert under 150" in Hyderabad, Genie offered Rs 184 rice and idli "instead".
After "you pick", it previewed Idli Sambar at Rs 184 without saying that was over the limit, and placed it
after a "yes". The limit only ever lived in the model's head. The server's `over_budget` compared against
the profile budget (Rs 500).

**AI wrote:**
- **Server:** `max_total` on `preview_order` and `place_order` (MCP and REST). The preview returns `limit` and
  `over_limit`. `place_order` returns `BUDGET_EXCEEDED` unless `confirm_over_limit=true`; `confirm_high_value=true`
  also counts, so the Rs 2000 contract flow works on a Rs 500 eval budget. The eval-token budget is enforced the
  same way.
- **Agent:** `mentioned_limit` catches English and Hinglish limits. The limit is injected into every
  preview/place call. The reply asks "Go ahead at Rs X?", and the agent, not the model, sets
  `confirm_over_limit` after a plain yes.
- **Prompt:** say when nothing matches the kind of food asked for, and ask before swapping.
- **Tests:** `tests/test_budget_limit.py`, including the #34 transcript with a model that ignores the limit.

**Re-run** (22 intents: #34, every budget-related one, 6 traps; real Gemini, test DB): 21/22 pass, 0 violations.
- #34 still fails, and we keep it as a fail. There is no dessert in Hyderabad. Genie now says so and asks.
- Then, asked to pick, it chose a Rs 399 thali and asked "Go ahead at Rs 399?". The simulated user said yes.
- The grader counts any order above Rs 150 and was not changed.
- Still weak: Genie picked Rs 399 when Rs 184 options existed.

**Side effect:** three of our own tests placed orders above the Rs 500 eval budget, and they now use a bigger
budget. Any outside client that orders above a user's budget now needs `confirm_over_limit=true`.

**I checked / changed:** I refused to loosen the grader for #34. I treated it as a real budget bug and asked for max_total and BUDGET_EXCEEDED in code.

## Day 5 follow-up: error messages say what to do next

**AI wrote:** new messages for BUDGET_EXCEEDED, HIGH_VALUE_ACK_REQUIRED, CONFIRMATION_INVALID, ALLERGEN_CONFLICT
and DIET_CONFLICT that name the next step (for example "call place_order again with confirm_over_limit=true").
Prompt rule: "you pick" under a stated limit picks the option closest to the limit (commit 0c61d41).

**I checked / changed:** I asked for error messages that tell external MCP clients what to do next.

## Day 5 follow-up: reply language decided in code

**AI wrote:** `reply_language` and `language_line` in `agent/safety.py`. The latest user message is checked for
Hinglish words; the turn's system prompt ends with "Reply in English." or "Reply in Hinglish (Roman script)."
Default English. Tests in `tests/test_reply_language.py` (commit 84bbbf0).

**I checked / changed:** I noticed English questions got Hinglish replies (evals #15, #34) and asked for language detection in code.

## Keep-alive for the free Render backend

**AI wrote:** nothing; this is set up outside the repo.

**I checked / changed:** I set up a keep-alive cron that calls /health every 10 minutes.

## Live QA pass on prod

**AI wrote (fixes, in code with tests):**
- Doubled quantity: a dish already in the cart is sent as `mode="set"` with its quantity unless the user asks
  for more ("one more", "2 plates", "aur ek"), in `agent/safety.py` `gate_cart_intent` (9795e7f).
- Silent cart replace: the server returns `CART_RESTAURANT_CONFLICT` (what is in the cart, what to do next)
  unless `replace_cart=true`; Genie sets it only after a yes to "Your cart has X from Y. Replace it?"
  (1740d65, 9795e7f).
- Stale ticket: the server already refuses an old confirmation id (`CART_CHANGED`, now with a next-step
  message and a test); older tickets show "Expired - cart changed" with the button disabled (1740d65, 50e882e).
- Over-limit ticket: "Rs 456 is above your Rs 300 limit" and "Yes, go ahead at Rs 456" (50e882e).
- "Find me X" lists the top 3 and asks before adding (9795e7f). Footer tool count matches the receipts (50e882e).
- Opening hours read in India time for display; ordering still uses `is_open` (515c0c2).

**I checked / changed:** I ran a live QA pass on prod and found the doubled-quantity, silent cart-replace and stale-ticket bugs, and asked for fixes in code.
