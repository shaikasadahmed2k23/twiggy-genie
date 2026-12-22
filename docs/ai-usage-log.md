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

**I checked / changed:** _(fill in)_
