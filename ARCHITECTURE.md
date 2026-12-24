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
    CD[Claude Desktop / Cursor / MCP Inspector]
    UI[Genie web app<br/>Next.js on Vercel]
  end

  subgraph Backend[FastAPI backend]
    REST[REST API<br/>/api/auth, /api/eval/token,<br/>/api/cart, /api/orders]
    MCP[MCP server<br/>/mcp · Streamable HTTP<br/>Bearer token per user]
    AGENT[Genie agent<br/>/api/chat · SSE stream<br/>MCP client of /mcp]
    SVC[Service layer<br/>search · cart · orders · ETA]
    GR[Guardrails<br/>diet · allergen · ₹2,000 · closed · injection]
    SIM[Order status simulator]
  end

  DB[(Supabase Postgres)]
  LLM[(LLM with tool calling)]

  CD -- MCP --> MCP
  UI -- rewrites /mcp, /api/* --> REST
  UI -- SSE --> AGENT
  AGENT -- MCP, user's token --> MCP
  AGENT -- prompts --> LLM
  MCP --> SVC
  REST --> SVC
  SVC --> GR
  SVC --> SIM
  SVC --> DB
```

Vercel rewrites `/mcp` and `/api/*` to the backend, so the **one live link** serves the UI, the
MCP endpoint and the eval token endpoint.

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
| Chat allergens / diet | Allergens the user mentions ("allergic to peanuts", "no nuts", "dairy nahi") are added to `exclude_allergens` on `search_restaurants` and `add_to_cart`, so the server stores and enforces them. A diet stated in chat blocks `add_to_cart` of a known dish that breaks it. |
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

## 6. Trade-offs (to be filled in as we go)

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
