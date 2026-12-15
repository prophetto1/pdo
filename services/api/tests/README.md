# API tests (Supabase Postgres)

The `services/api` pytest suite runs only against a disposable database on the single Supabase `dev` branch. Embedded, file-backed, local, and canonical `postgres` test targets are rejected.

## Prerequisites

- SOPS access to `secrets/dev/pdo-supabase.yaml`
- `uv` project environment for `services/api` (see repo root `AGENTS.md`)

## Running the full API suite

From the repo root:

```powershell
pnpm run test:api
```

The runner:

1. Loads the direct Supabase `dev` URL through SOPS.
2. Creates a uniquely named `pdo_test_*` database.
3. Runs Alembic migrations to `head`.
4. Runs the API compile check and pytest suite.
5. Terminates connections to that exact temporary database and drops it in cleanup, including after a test failure.

The runner refuses loopback hosts, pooled admin URLs, the canonical `postgres` database, and names outside the `pdo_test_*` namespace.

## Verification entry points

```powershell
pnpm run verify-local
```

Or only the endpoint-contract slice:

```powershell
pnpm run test:endpoint-contracts
```

## Fixtures

- `postgres_engine` — session-scoped shared engine (migrated once)
- `postgres_db` — function-scoped engine with truncated application tables between tests

Helpers live in `tests/postgres_support.py`:

- `require_test_database_url()` — read and validate `PDO_TEST_DATABASE_URL`
- `bootstrap_chat_session(engine)` — seed owner/workspace/chat session
- `postgres_database_config()` — config dict for store factory tests

## Database lifecycle contract

Do not set a reusable `PDO_TEST_DATABASE_URL`. Tests must run through the repository wrapper so each invocation receives its own temporary Supabase database and cleanup is guaranteed. The canonical `postgres` database is never truncated by the test harness.
