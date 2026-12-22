# Twiggy Genie

Food-delivery backend and MCP server for India AI Open, Round 2. See `ARCHITECTURE.md` for the design
and `CLAUDE.md` for the contract and rules.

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
