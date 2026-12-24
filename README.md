# Twiggy Genie

Food-delivery backend and MCP server for India AI Open, Round 2. See `ARCHITECTURE.md` for the design
and `CLAUDE.md` for the contract and rules.

## Run locally

From `backend/`, with the virtualenv active and `.env` filled in (see `.env.example`):

```
uvicorn app.main:app --reload --port 8000
```

`GET http://localhost:8000/health` should return `{"status": "ok", "db": "up"}`. The local server uses
`DATABASE_URL`, so anything you create through it lands in that database.

## Connect an MCP client

The MCP server is served over **Streamable HTTP** at `/mcp` (`/mcp/` works too, with no redirect).
Every request needs `Authorization: Bearer <token>`; without a valid token it returns 401.
Each token belongs to one user, whose diet, allergens, city, budget and delivery address come from
their profile and are enforced by the server.

**1. Get a token.** To use your own account, see
[Connect your own AI assistant](#connect-your-own-ai-assistant). For a throwaway test user,
`POST /api/eval/token` creates a fresh user with the given profile. The token is valid for 7 days.

bash:

```
TOKEN=$(curl -s -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}' \
  | sed 's/.*"token":"\([^"]*\)".*/\1/')
```

PowerShell:

```powershell
$body = @{ diet = "veg"; allergens = @("peanut"); city = "Bengaluru"; budget = 500 } | ConvertTo-Json
$TOKEN = (Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/eval/token `
  -ContentType "application/json" -Body $body).token
```

`diet` is one of `veg`, `jain`, `eggetarian`, `nonveg`. Use the deployed URL instead of
`localhost:8000` to connect to the live server.

**2. URL and header.**

| | |
|---|---|
| URL | `http://localhost:8000/mcp` (or `https://<your-backend>/mcp`) |
| Transport | Streamable HTTP |
| Header | `Authorization: Bearer tg_...` |

**3. MCP Inspector.** Run the UI with `npx @modelcontextprotocol/inspector`, then choose transport
"Streamable HTTP", enter the URL, and add the `Authorization` header with the value `Bearer tg_...`.
Or use the CLI.

bash:

```
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/list

npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/call \
  --tool-name get_menu --tool-arg restaurant_id=R001
```

PowerShell:

```powershell
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http `
  --header "Authorization: Bearer $TOKEN" --method tools/list

npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http `
  --header "Authorization: Bearer $TOKEN" --method tools/call `
  --tool-name get_menu --tool-arg restaurant_id=R001
```

The Inspector's 2.x releases need Node 22.23.4 or later. On an older Node, use
`@modelcontextprotocol/inspector@0.21.2`, which has the same CLI flags.

**4. Cursor.** Add this to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer tg_..." }
    }
  }
}
```

**5. Claude Desktop.** Claude Desktop's config file starts local (stdio) servers, so bridge to the
HTTP endpoint with `mcp-remote`. Add this to `claude_desktop_config.json`; the header goes in an
environment variable because of how spaces in args are handled on Windows:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8000/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer tg_..." }
    }
  }
}
```

**Tools:** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`,
`track_order` and `cancel_order`. `place_order` only works with a `confirmation_id` from
`preview_order`. Totals above ₹2,000 also need `confirm_high_value=true`. Failures come back as
tool errors (`isError`) that carry `{"error": {"code": "...", "message": "..."}}`.

**Allowed hosts.** `/mcp` checks the `Host` header to block DNS-rebinding attacks. `localhost` and
`127.0.0.1` always work. Any other host name the server is reached by (for example the Render
host) must be listed in `MCP_ALLOWED_HOSTS`, or requests get `421 Invalid Host header`. A browser
`Origin` must be one of those hosts or appear in `CORS_ORIGINS`.

## Connect your own AI assistant

To use Twiggy from your own Claude Desktop, Cursor or other MCP client as **yourself** (your diet,
allergens, address and orders), log in and exchange your login token for an MCP token. Only a login
token can issue one. MCP tokens last 30 days, and the token itself is shown only once: the server
stores only its hash, so copy it into your client's config straight away.

bash:

```
WEB=$(curl -s -X POST http://localhost:8000/api/auth/login -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "password": "your-password"}' | sed 's/.*"token":"\([^"]*\)".*/\1/')

curl -s -X POST http://localhost:8000/api/mcp/token -H "Authorization: Bearer $WEB"
# {"id": "...", "token": "tg_...", "created_at": "...", "expires_at": "..."}
```

PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/auth/login -ContentType "application/json" `
  -Body (@{ email = "you@example.com"; password = "your-password" } | ConvertTo-Json)
$mcp = Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/mcp/token `
  -Headers @{ Authorization = "Bearer $($login.token)" }
$mcp.token
```

Put the `tg_...` token in the client config shown above (Cursor's `headers`, or `TWIGGY_AUTH` for
Claude Desktop), with the URL `https://<your-backend>/mcp`.

To see your MCP tokens and revoke one you no longer use (for example a lost laptop), use the
commands below. The list never shows the tokens themselves. A revoked token gets 401 on `/mcp`
immediately.

bash:

```
curl -s http://localhost:8000/api/mcp/tokens -H "Authorization: Bearer $WEB"
curl -s -X DELETE http://localhost:8000/api/mcp/tokens/<id> -H "Authorization: Bearer $WEB"
```

PowerShell:

```powershell
Invoke-RestMethod -Uri http://localhost:8000/api/mcp/tokens -Headers @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Method Delete -Uri http://localhost:8000/api/mcp/tokens/<id> `
  -Headers @{ Authorization = "Bearer $($login.token)" }
```

## Genie chat (agent backend)

Genie is the chat agent behind the web app. It is an MCP client of this server's own `/mcp`: every
action goes through the same 8 tools, as the signed-in user, with a short-lived server-side MCP
token that never reaches the browser. Gemini (`GEMINI_MODEL`, default `gemini-2.5-flash`, thinking off) answers
first; on an error or timeout Groq (`GROQ_MODEL`, default `openai/gpt-oss-120b`) takes over.
Set `GEMINI_API_KEY` and/or `GROQ_API_KEY` in `.env`.

Endpoints (all need a web login token from `/api/auth/login`):

- `POST /api/chat` with `{"message": "...", "conversation_id": "..."}` (leave the id out to start a
  conversation). The response is a Server-Sent Events stream: `conversation`, `text_delta`,
  `tool_start {name, args}`, `tool_end {name, ok, error_code, latency_ms, summary, blocked}`,
  `cart` (after any cart change), `preview`, `order`, then `done {usage}` or `error`. When no model
  can answer (both failed or timed out), `error` has code `LLM_UNAVAILABLE` and a friendly message.
  `done.usage` includes `tokens_in_per_request`; each model call is also logged (`app.agent.genie`),
  and every LLM failure is logged with provider, HTTP status and the provider's error body.
- `GET /api/conversations` and `GET /api/conversations/{id}`: your own conversations only (404 otherwise).

The agent finds the server at `http://127.0.0.1:$PORT` (Render sets `PORT`), else `BACKEND_URL`,
whichever answers `/health` first. Locally, keep `BACKEND_URL` on the port uvicorn runs on.

Chat from the terminal against a running server (from `backend/`):

```
python scripts/chat_cli.py --email you@example.com            # asks for the password
python scripts/chat_cli.py --signup --email new@example.com   # create an account first
```

The safety gates Genie enforces in code (not only in its prompt) are described in
`ARCHITECTURE.md`, section "Genie agent".

## Deploy (Render)

`render.yaml` defines the backend web service. It runs from `backend/`, uses Python 3.12 (set in
`backend/.python-version`), starts with `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, and
health-checks `/health`. Enter the env vars it lists in the Render dashboard. Set
`MCP_ALLOWED_HOSTS` to the service's host name (for example `twiggy-genie-backend.onrender.com`), or
`/mcp` will refuse requests that arrive under that name.

## Testing

Tests run against a **separate test database**, never the production one.

1. Create a second Supabase project, run the migrations in `backend/db/migrations/` in order
   (001, 002, ...) and seed the dataset into it.
2. Put its session-pooler URL in `.env` as `TEST_DATABASE_URL` (see `.env.example`).
   pytest refuses to start if `TEST_DATABASE_URL` is missing or points at the same database as
   `DATABASE_URL` (same host, port, database and user).
3. Run from `backend/`:

```
pytest -n 4                  # full suite, 4 parallel workers
pytest -n 4 -m "not slow"    # skip the slowest end-to-end tests while developing
pytest -m live               # the one live LLM smoke test (skipped unless GEMINI_API_KEY is set)
pytest tests/test_cart.py    # a single file, serially
```

Every test runs in its own transaction that is always rolled back, so even the test database is
left unchanged. If a migration is not yet applied to the test database, tests apply it inside that
transaction; this works but serialises parallel workers, so apply new migrations to the test
database too.

Agent tests use a scripted fake LLM and make no API calls. The only test that calls a real model is
`tests/test_agent_live.py` (marked `live`), and it is skipped unless `GEMINI_API_KEY` is set; it runs
as part of `pytest` when the key is set, so deselect it with `-m "not live"` if you don't want that.
