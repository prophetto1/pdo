import { fileURLToPath } from "node:url";

import { readMigrationFiles } from "drizzle-orm/migrator";
import { drizzle } from "drizzle-orm/node-postgres";
import { sql } from "drizzle-orm";
import { Pool } from "pg";

import { readTaskerMigrationDatabaseUrl } from "./runtime-config.js";

const pool = new Pool({ connectionString: process.env.PDO_TASKER_MIGRATION_DATABASE_URL
  ?? readTaskerMigrationDatabaseUrl() });
const database = drizzle(pool);
const migrationsSchema = "tasker";
const migrationsTable = "__drizzle_migrations";

try {
  const ownership = await database.execute<{
    currentUser: string;
    schemaOwner: string;
  }>(sql`
    select current_user as "currentUser", pg_get_userbyid(nspowner) as "schemaOwner"
    from pg_namespace
    where nspname = ${migrationsSchema}
  `);
  const currentUser = ownership.rows[0]?.currentUser;
  const schemaOwner = ownership.rows[0]?.schemaOwner;
  if (!currentUser || schemaOwner !== currentUser) {
    throw new Error(
      `Tasker migrations require the existing tasker schema to be owned by the scoped migration role (current=${currentUser ?? "unknown"}, owner=${schemaOwner ?? "missing"}).`,
    );
  }

  const migrations = readMigrationFiles({
    migrationsFolder: fileURLToPath(new URL("../drizzle", import.meta.url)),
  });
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS ${sql.identifier(migrationsSchema)}.${sql.identifier(migrationsTable)} (
      id SERIAL PRIMARY KEY,
      hash text NOT NULL,
      created_at bigint
    )
  `);
  const appliedMigrations = await database.execute<{
    createdAt: string | number | null;
  }>(sql`
    select created_at as "createdAt"
    from ${sql.identifier(migrationsSchema)}.${sql.identifier(migrationsTable)}
    order by created_at desc
    limit 1
  `);
  const lastAppliedAt = Number(appliedMigrations.rows[0]?.createdAt ?? -1);

  await database.transaction(async (transaction) => {
    for (const migration of migrations) {
      if (lastAppliedAt >= migration.folderMillis) continue;
      for (const statement of migration.sql) {
        if (statement.trim()) await transaction.execute(sql.raw(statement));
      }
      await transaction.execute(sql`
        insert into ${sql.identifier(migrationsSchema)}.${sql.identifier(migrationsTable)}
          (hash, created_at)
        values (${migration.hash}, ${migration.folderMillis})
      `);
    }
  });
  console.info("[lia-tasker] database migrations applied");
} finally {
  await pool.end();
}
