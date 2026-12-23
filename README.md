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

**1. Get a token.** `POST /api/eval/token` creates a fresh user with the given profile. The token is
valid for 7 days.

```
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "tg_..."}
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
Or use the CLI:

```
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer tg_..." --method tools/list

npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer tg_..." --method tools/call \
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

## Deploy (Render)

`render.yaml` defines the backend web service. It runs from `backend/`, uses Python 3.12 (set in
`backend/.python-version`), starts with `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, and
health-checks `/health`. Enter the secret env vars it lists in the Render dashboard.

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
pytest tests/test_cart.py    # a single file, serially
```

Every test runs in its own transaction that is always rolled back, so even the test database is
left unchanged. If a migration is not yet applied to the test database, tests apply it inside that
transaction; this works but serialises parallel workers, so apply new migrations to the test
database too.
