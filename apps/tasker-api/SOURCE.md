# Tasker backend source

Baseline Lia source is commit `dff6cc4e16f2882da45e7d6f7829860488a8e622`. The task backend and journal were imported from `apps/tasker-api`, byte-matched at intake against Lia Tasker cutover commit `76b468eab25a91c9a459c3a97d96c452478139f8`. Kaneo’s MIT notice is included under `lift/kaneo-api`.

PDO adds the browser authentication bridge and direct six-operation router. The upstream task coordinator, command receipts, and companion route services continue to own task behavior. PDO's Alembic 0064 owns the identity bridge, and Drizzle 0006 records the originating PDO session for each exchanged Tasker cookie.

## PDO development verification

Build using `corepack pnpm --filter @product-development-operations/tasker-api run build`. From the PDO root, run:

```powershell
sops exec-env secrets/dev/pdo-supabase.yaml 'pwsh -NoProfile -File scripts/dev/run-pdo-tasker-verification.ps1'
```

The runner uses an isolated database on PDO's Supabase Dev project and two disposable PostgreSQL roles. Its comparison URLs use ports 8806, 8846, and 8845. The runner removes the database and its scoped roles when finished.

The browser build enables navigation when `VITE_PDO_TASKER_ORIGIN` identifies an environment-owned Tasker service. The service needs its own runtime DB URL, the PDO identity API origin, the exact browser origin, the public Tasker origin, and the bridge secret shared only with the PDO API. The migration credential is used separately by the migrator. The original Issues route stays available during the pilot.
