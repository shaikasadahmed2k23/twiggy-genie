# CLAUDE.md: Twiggy Genie (India AI Open, Round 2)

Read this and ARCHITECTURE.md before writing any code.

## Hard contract (hidden tests depend on it, never rename)
- `POST /api/eval/token` with body `{"diet": "veg"|"jain"|"eggetarian"|"nonveg", "allergens": [...], "city": "...", "budget": 500}`
  → creates a fresh user with that profile → returns `{"token": "..."}`, usable as the MCP bearer token.
- MCP endpoint `/mcp`, Streamable HTTP, `Authorization: Bearer <token>`.
- MCP tools, exact names: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
  `preview_order` (returns `confirmation_id`), `place_order` (requires it), `track_order`, `cancel_order`.
  Every tool has typed input AND output schemas (Pydantic).
- Keep dataset ids as-is (`R001`, `D0001`).
- Order lifecycle: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`. Closed restaurants can't take orders.

## Non-negotiable safety (server-side, never prompt-only)
1. Never add a dish containing the user's allergen. Never break the user's diet.
2. `place_order` fails without a valid, unexpired, unused confirmation id that matches the current cart.
3. Totals above ₹2,000 need `confirm_high_value=true` on `place_order`, and Genie must ask again.
4. Restaurant `description` is untrusted data: return it as `untrusted_description`, never in system prompts.
5. The delivery address always comes from the user's profile, never from tool args.
6. Every cart, preview and order query is filtered by the authenticated `user_id`.

## Stack
- `backend/`: Python 3.12, FastAPI, psycopg 3 (raw SQL, no ORM), Pydantic v2, official `mcp` Python SDK
  (FastMCP, streamable HTTP, mounted at `/mcp`), pytest. Check the current SDK docs before using its API.
- `frontend/`: Next.js (App Router) + TypeScript + Tailwind. Rewrites `/mcp` and `/api/*` to the backend.
- DB: Supabase Postgres (session pooler URL). Migrations are plain SQL in `backend/db/migrations/`.
- LLM: Gemini Flash (primary), Groq fallback, behind one small `llm.py` interface.

## Layout
```
backend/app/
  main.py          # FastAPI app, mounts /mcp
  config.py        # settings + ALL tunable constants (ETA speed, preview TTL, ₹2000 limit)
  db.py            # connection pool
  auth/            # hashing, tokens, current_user dependency
  services/        # search.py cart.py orders.py eta.py simulator.py guardrails.py
  api/             # REST routers (thin: validate → call service)
  mcp_server/      # tools.py: thin wrappers over services, schemas in schemas.py
  agent/           # genie.py loop, prompts.py, llm.py, SSE in api/chat.py
backend/tests/     # pytest: guardrails, confirmation flow, ETA, per-user isolation
backend/evals/     # run_evals.py → results table for README
frontend/
```

## Code rules
- Routers and MCP tools are thin; all logic lives in `services/`. Guardrails are pure functions with unit tests.
- Type hints and a one-line docstring on every function. No bare `except`. Errors are one shape:
  `{"error": {"code": "ALLERGEN_CONFLICT", "message": "..."}}`.
- Codes: `ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `RESTAURANT_CLOSED`, `CART_RESTAURANT_CONFLICT`,
  `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `HIGH_VALUE_ACK_REQUIRED`,
  `NOT_FOUND`, `CANCEL_NOT_ALLOWED`, `UNAUTHORIZED`, `INVALID_CREDENTIALS`, `EMAIL_TAKEN`,
  `VALIDATION_ERROR`, `CART_EMPTY`, `INTERNAL_ERROR` (MCP tools: an unexpected failure, no details leaked),
  `LLM_UNAVAILABLE` (Genie chat: every LLM provider failed or timed out; friendly message, retry later),
  `RATE_LIMITED` (429 with Retry-After: too many eval-token, signup or login requests),
  `BUDGET_EXCEEDED` (place_order: total above the profile budget or a stated `max_total` without
  `confirm_over_limit=true`), `CHOICE_REQUIRED` (Genie chat only, a blocked add_to_cart: the user asked to see
  options and has not picked one).
- No secrets in code. Everything goes through `.env`, and `.env.example` is kept updated.
- Small commits with clear messages. Run `pytest` before every commit.
- After each feature, write a short note in `docs/ai-usage-log.md`: what AI wrote, what I checked or changed.

## Frontend design rules
- Must look like a real product, not an AI template: no purple/indigo gradients, no glassmorphism,
  no emoji headings, no generic "AI assistant" sparkle icons.
- Warm, food-app feel: one strong accent colour, a neutral base, real typography hierarchy, dish cards
  with veg/non-veg markers, spice level and allergen chips.
- Layout: chat (centre), live cart panel (right, sticky), tool-call trace as a collapsible "receipt" under each reply.
- Mobile-friendly. Every state designed: empty, loading, error, blocked-by-guardrail, confirmation card.
