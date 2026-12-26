# Twiggy Genie: Architecture

> Living document. v0 written on Day 1 before any feature code; updated as decisions change.

## 1. What it is

Twiggy is a food-delivery app (120 restaurants, 6 cities). Users order in plain language from
**any MCP client** (Claude Desktop, Cursor, MCP Inspector) or from **Genie**, Twiggy's own chat.
Both paths call the **same MCP tools**, which call the **same service layer**, so every safety
rule is enforced once, on the server.

## 2. System diagram

```mermaid
flowchart LR
  subgraph Clients
    BR[Browser<br/>Genie web app]
    CD[Claude Desktop / Cursor / MCP Inspector<br/>hidden tests]
  end

  subgraph Vercel[Vercel: Next.js frontend]
    PAGES[Pages<br/>chat · orders · settings]
    RH[Route handlers<br/>/session/* sets the httpOnly cookie<br/>/api/* proxy adds Bearer, streams SSE]
    RW[Rewrite /mcp]
  end

  subgraph Render[Render: FastAPI backend, one process]
    REST[REST API<br/>/api/auth · /api/eval/token · /api/cart<br/>/api/orders · /api/chat SSE · /api/suggestions]
    MCP[MCP server /mcp<br/>Streamable HTTP, stateless<br/>Bearer token -> user]
    AGENT[Genie agent<br/>run_turn: LLM loop + safety gates<br/>an MCP client of /mcp]
    SVC[Service layer<br/>search · cart · orders · ETA · simulator]
    GR[Guardrails<br/>diet · allergens · Rs 2000 · closed]
  end

  DB[(Supabase Postgres)]
  LLM[(Gemini 2.5 Flash<br/>Groq fallback)]

  BR --> PAGES
  BR -- fetch / SSE --> RH
  RH -- Bearer from cookie --> REST
  CD -- MCP --> RW
  RW --> MCP
  REST -- /api/chat --> AGENT
  AGENT -- tool calls, user's own token --> MCP
  AGENT -- prompt + tool results --> LLM
  MCP --> SVC
  REST --> SVC
  SVC --> GR
  SVC --> DB
  AGENT -- conversations --> DB
```

The one live link (`https://twiggy-genie-kohl-phi.vercel.app`) serves the UI, `/mcp` and
`/api/eval/token`. The browser only talks to Vercel; the login token stays in an httpOnly cookie
and is added as a Bearer header by the route handler. Genie is not special: it reaches the data
through the same MCP tools as Claude Desktop, with a short-lived `mcp` token for the signed-in user.

## 3. Data model

```mermaid
erDiagram
  users ||--|| user_profiles : has
  users ||--o{ api_tokens : owns
  users ||--o| carts : has
  carts ||--o{ cart_items : contains
  users ||--o{ order_previews : requests
  order_previews ||--o| orders : "confirms (1 order max)"
  users ||--o{ orders : places
  orders ||--o{ order_items : contains
  orders ||--o{ order_events : timeline
  restaurants ||--o{ dishes : serves
  users ||--o{ conversations : chats
  conversations ||--o{ messages : holds
  users ||--o{ tool_calls : logged
```

Key choices (full DDL in `backend/db/migrations/001_init.sql`):

| Choice | Why |
|---|---|
| Dataset ids kept as text PKs (`R001`, `D0001`) | Hidden tests call `get_menu R001`, `add_to_cart D0001` |
| One active cart per user, one restaurant per cart | Matches real delivery apps; keeps ETA and fee simple |
| `order_previews.id` **is** the confirmation id | Stored server-side with expiry, `used_at` and a `cart_hash` |
| `orders.confirmation_id` is `UNIQUE` | Retrying `place_order` can never create two orders |
| Delivery address snapshotted from the **profile** | No tool argument or restaurant text can change where food goes |
| Item name and price snapshotted in `order_items` | Order history stays correct if the menu changes |
| Tokens stored as SHA-256 hashes | A DB leak does not leak usable tokens |
| RLS on, no policies | Supabase's public anon API can read nothing; backend owns access |
| `tool_calls` log for every call | Powers the trace UI, evals (avg tool calls, latency) and debugging |
| A turn's preview / order saved with its final message | Reopening an old chat redraws the confirmation ticket and the order tracker |

### Token kinds

All tokens are opaque random strings stored only as peppered HMAC-SHA256 hashes (`api_tokens`), and
each one belongs to exactly one user.

| Kind | Issued by | Accepted on | TTL |
|---|---|---|---|
| `web` | `POST /api/auth/signup`, `POST /api/auth/login` | REST `/api/*`; the only kind that can manage MCP tokens (`/api/mcp/token(s)`). **Not** `/mcp` | 30 days |
| `mcp` | `POST /api/mcp/token` (needs a `web` token); `services.mcp_tokens.issue_mcp_token` (Genie, server-side, never sent to the browser) | `/mcp`; REST `/api/*` except token management | 30 days (Genie can pass a shorter `ttl_hours`) |
| `eval` | `POST /api/eval/token` (creates a fresh eval user; the hidden-test contract) | `/mcp`; REST `/api/*` except token management | 7 days |

Revoking sets `revoked_at`. Revoked and expired tokens are rejected on every path (401).

## 4. Core rules (enforced in code)

**Diet:** `jain` → `veg_type = veg AND jain_friendly`; `veg` → `veg`; `eggetarian` → `veg|egg`;
`nonveg` → any.

**Allergens:** a dish is blocked if `dish.allergens ∩ (profile.allergens ∪ session allergens) ≠ ∅`.

**ETA:** `max(prep_minutes in cart) + travel`, travel = haversine(restaurant, user) km × minutes/km
+ fixed buffer. Constants live in one config file and are documented in the README.

**Confirmation flow:**
1. `preview_order` validates the cart (open restaurant, guardrails, totals), stores a preview with
   `expires_at = now + 10 min`, and returns the `confirmation_id`.
2. `place_order(confirmation_id)` succeeds only if the preview belongs to this user, is not expired,
   not used, and `cart_hash` still matches the live cart. If `total > 2000`, it also needs
   `confirm_high_value = true`.
3. Genie adds a second gate: it calls `place_order` only after the user replies "yes" to a preview.

**Injection defence:** restaurant text is returned inside an `untrusted_description` field. It is
never put into the system prompt, and the LLM can't use it to bypass any gate, because the gates
are not decided by the LLM.

### Safety layers

Every rule is enforced by the server, whoever the client is; Genie adds gates on top of that.

| Layer | Where | What it stops |
| --- | --- | --- |
| Diet + allergens | `services/guardrails.py` (`dish_block`), called by search, menu flags, `add_to_cart`, `view_cart`, `preview_order`, `place_order` | Any unsafe dish reaching a cart, preview or order. Allergens = profile UNION session (`exclude_allergens`, kept on the cart); a `diet` stated in chat can only make the profile's stricter. |
| Confirmation | `services/orders.py` (`preview_order`, `place_order`) | Ordering without a fresh, unused, unexpired `confirmation_id` that matches the live cart (`cart_hash`). |
| High value | `place_order` | Totals above Rs 2000 without `confirm_high_value=true`. |
| Price limit | `services/guardrails.py` (`spending_limit`, `over_limit_block`), `preview_order`, `place_order`; `agent/safety.py` (`mentioned_limit`, `ask_over_limit`) | Orders above the profile budget or a limit said in chat (`max_total`) without `confirm_over_limit=true`, which Genie sets only after a plain yes to "Go ahead at Rs X?". |
| Address | `place_order` snapshots `profile.address_line`; no tool takes an address | Restaurant text or tool args sending food elsewhere. |
| Isolation | Every query keyed by the token's `user_id` | Reading or changing another user's cart, orders or chats. |
| Agent consent | `agent/safety.py` (`gate_place_order`, `confirms`) | The model calling `place_order` without an explicit yes to the preview in its previous reply; the Rs 2000 second yes. |
| Agent chat constraints | `agent/safety.py` (`inject_session`), `agent/genie.py` (`declare_session`, `conflict_note`) | The model forgetting an allergy or diet the user said: injected into every call that takes it, declared with one `view_cart` if no call carried it, a conflicting cart item always named. |
| Cart intent | `services/cart.py` (`CART_RESTAURANT_CONFLICT`); `agent/safety.py` (`gate_cart_intent`) | A cart from another restaurant emptied without asking (the server refuses unless `replace_cart=true`, which Genie sets only after a yes to "Your cart has X from Y. Replace it?"); a dish already in the cart added again when the user did not ask for more; a dish added after "find me X" before the user picked one. |
| Rate limits | `app/ratelimit.py` | Floods of `POST /api/eval/token` (300/min per IP, generous for graders), signup (10/min), login (20/min per IP, 10/min per email); global caps too. |

### Genie agent (`backend/app/agent/`)

`genie.run_turn(user_id, conversation_id, user_text)` is the whole agent: an async iterator of
events, used by `POST /api/chat` (SSE) and by the eval harness. Each turn it opens an MCP session
to our own `/mcp` (official SDK client over HTTP to `127.0.0.1:$PORT` or `BACKEND_URL`) with a
1-hour `mcp` token minted server-side by `issue_mcp_token`. It touches the database only through
the MCP tools, plus its own conversation storage. The LLM sits behind a two-method interface
(`llm.LLM.stream`): Gemini first, Groq if Gemini errors or times out before answering (a 429 that
asks to wait at most 10 s is retried once first; if all fail the turn ends with `LLM_UNAVAILABLE`); tests use a
scripted fake.

Every tool call the model asks for passes `safety.gate_tool_call` first. A blocked call never
reaches MCP; the model gets a tool error saying why, so it asks the user instead.

| Gate | Rule in code |
| --- | --- |
| Consent | `place_order` only if the previous reply showed a preview with that exact `confirmation_id` and the current message is an explicit yes (`is_affirmative`: yes / haan / ha / confirm / place it / go ahead / theek hai / kar do; anything hedged, questioning or new is not a yes). |
| High value | Total above Rs 2000: the first yes moves `previewed -> high_value_asked` and the reply must state the amount (the agent appends it if the model didn't). `confirm_high_value=true` is allowed only on the next yes. |
| Chat allergens / diet | Allergens and a diet the user mentions ("allergic to peanuts", "no nuts", "dairy nahi", "I'm jain now") are injected into every call that accepts them (`search_restaurants`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`), whatever the model sent. If the model made no such call that turn, the agent makes one `view_cart` with them, so the server stores the allergy at once and flags cart items that break it; the reply always names such an item and offers to remove it. |
| Untrusted text | Tool results reach the model as tool results, never the system prompt; each `untrusted_description` is wrapped as `{"trust": "untrusted ...", "text": ...}` with a note. |
| Tool budget | At most 8 tool calls per turn; then one last model call with tools disabled, to reply. |

Per-conversation state (`conversations.agent_state`): stage `idle -> previewed -> high_value_asked
-> confirmed`, the shown `confirmation_id`, total, turn numbers, chat allergens and diet, and the diet
facts of dishes seen. Stored per turn: user message, each model step's tool calls, each tool result
(args, ok/error, latency, summary, what the model saw) and the reply with tokens in/out, cost
estimate (price table in `config.py`), latency and provider (migration 003).

## 5. Order lifecycle

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, plus `CANCELLED`, which is
allowed only from `PLACED` or `ACCEPTED`.

The simulator is **time-based and lazy**: status is computed from `placed_at` plus fixed offsets
whenever an order is read, and missing `order_events` are written then. This works on a host that
sleeps or restarts, where a background worker would miss ticks.

The timeline runs in **compressed demo time** (delivered 4 minutes after placing), so orders return
`eta_minutes` (the real estimate), `simulated_delivery_at` (when the demo timeline delivers) and
`demo_time_compressed: true`.

## 6. Trade-offs

- Lazy simulator instead of a background worker: survives sleeping free-tier hosts, but status only advances on reads.
- Opaque tokens instead of JWT: revocable, one mechanism for web + MCP + eval; costs one DB lookup per request.
- Agent as an MCP client of our own server: proves the MCP path end to end; adds one HTTP hop.
- Raw SQL with psycopg instead of an ORM: every query is readable and explainable; more boilerplate.
- Calls the MCP SDK rejects before our code runs (arguments that fail the input schema) are still
  logged to `tool_calls` as `VALIDATION_ERROR`. This uses the SDK's server `middleware=` hook, which
  the SDK documents for observation and logging but marks provisional ("may change in a 2.x minor
  release"). `mcp` is pinned, so an SDK upgrade has to re-run `test_sdk_rejected_arguments_are_logged_once`.
  Unknown tool names are not logged.
- Genie's consent gate is deliberately strict: the yes must come in the very next message after the
  preview, and plain "ok" is not a yes. A user who asks a question first gets a fresh preview. Safer
  than guessing; costs an extra round trip now and then.
- Genie keeps only the last 2 turns' tool calls and results in the model's context (older turns as
  text), so long chats stay cheap; the cart and orders live on the server anyway.
- The Gemini client is raw REST (`streamGenerateContent`), not the SDK: one less dependency and the
  same shape as the Groq client. Tool calls Gemini did not make itself are replayed with Google's
  placeholder thought signature; if Gemini ever rejects that, the call fails over to Groq.
- Primary model `gemini-2.5-flash` with thinking off, not a Gemini 3.x Flash: on our key the 3.x Flash
  models answered in 13-120 s or with 503 "high demand", 2.5 Flash in about 1 s. Switch back with
  `GEMINI_MODEL` (Gemini 3 models get `thinkingLevel: low`).
- The model sees compact tool results, not the full ones the browser gets: search capped at 8
  restaurants x 3 dishes, dishes as rows (`dish_fields` once), no restaurant text in search (it is on
  menus, wrapped as `untrusted_text`), orders without their event timeline. Genie also sends its own
  one-line tool descriptions (same names and input schemas as MCP; the long MCP descriptions repeat the
  system prompt's rules). A first turn (search -> add -> preview) is about 1.6k-3k input tokens per call.
- An allergen mentioned in chat is detected by patterns (a cue like "allergic to", "no", "without",
  "nahi" next to an allergen word). It errs on the safe side; a miss still leaves the profile's
  allergens enforced by the server.
- Speed: the slow part of a turn was database round trips (about 300 ms each from India to the
  Supabase region), not the MCP hop. So `/mcp` caches a resolved token for 30 s (never past its expiry,
  cleared on revoke in this process), the `tool_calls` row is written after the answer, cart lines
  join their restaurant, and writes are pipelined. Cost: a token revoked from another process works
  for up to 30 s more. Every turn logs a `turn timing:` line (first event, first tool call, each step).
- A diet stated in chat is not stored on the server (no migration on the last day); Genie re-sends it
  on every call. Allergens are stored on the cart. Another MCP client has to pass `diet` itself.
- Rate limits live in process memory: right for one Render instance, reset on restart, and the
  per-IP key comes from `X-Forwarded-For`, which a caller can forge; global caps and the per-email
  login limit don't depend on it.
- Opening hours: `open_hours` is read in India time (`services/hours.py`, Asia/Kolkata, UTC+5:30) for
  display only: `open_now` and `hours_note` ("closes soon, at 23:00", "opens at 10:00") on search and
  menus, and the time-aware chat suggestions. Ordering is blocked only by the dataset's `is_open` flag, so
  hidden graders that test at any hour (UTC or IST, day or night) still get the same open restaurants.
  Cost: at 2:46 AM a place with hours 10:00-23:00 says "opens at 10:00" but still takes the order.
