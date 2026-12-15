# PDO

Product Development Operations is a project workspace for people and their coding agents. It includes a React web app, a FastAPI service, PostgreSQL persistence, and a Windows companion for local agent execution.

## Develop locally

Install Node.js 22 or later, pnpm 10.16.1, Python 3.12 and uv. Set the environment variable `PDO_DEV_DATABASE_URL` to a PostgreSQL connection string for your development Supabase project. Keep connection strings in your local environment.

```sh
pnpm install --frozen-lockfile
uv sync --directory services/api --frozen
pnpm dev
```

The web app listens on `http://127.0.0.1:8800` and the API on `http://127.0.0.1:8840`. For the Windows companion, use [the local runtime instructions](services/local-runtime/README.md).

## Verify changes

Run `pnpm web:build` for the web app. The GitHub checks build the web app, rehearse the API migrations against disposable PostgreSQL, run the API regression suite, and exercise the Windows companion. Use a disposable database for the API tests.

[License](LICENSE) and [third-party notices](NOTICE).
