import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8');
const sha256 = (relative) => crypto.createHash('sha256').update(fs.readFileSync(path.join(root, relative))).digest('hex');

const receiptHelper = read('services/api/scripts/pdo_test_run_receipt.py');
const manager = read('services/api/scripts/supabase_test_database.py');
const wrapper = read('scripts/dev/supabase-test-database.ps1');
const tasker = read('scripts/dev/pdo_tasker_verification.py');
const taskerRunner = read('scripts/dev/run-pdo-tasker-verification.ps1');
const packageJson = JSON.parse(read('package.json'));

test('pinned shared Add Agent validator and explicit wrapper contract are present', () => {
  assert.match(
    receiptHelper,
    /def validate_add_agent_target\(database_url: str, \*, fixture_mode: bool = False\) -> dict:/,
  );
  assert.match(receiptHelper, /return \{"lane": "direct", "database_name":/);
  assert.match(receiptHelper, /return \{"lane": WINDOWS_DEV_POOLER_LANE, "database_name":/);
  assert.match(wrapper, /\[Alias\("TestDatabaseLane"\)\]/);
  assert.match(wrapper, /\[ValidateSet\("direct", "windows-dev-pooler"\)\]/);
  assert.match(wrapper, /\[string\] \$HarnessDatabaseLane = "direct"/);
  assert.match(wrapper, /\$PSBoundParameters\.ContainsKey\("HarnessDatabaseLane"\)/);
  assert.equal(/\[string\] \$TestDatabaseLane\b/.test(wrapper), false);
  assert.match(wrapper, /\[string\] \$ResultPath = ""/);
  assert.match(wrapper, /Invoke-PdoSupabaseTestDatabaseManager -Action create -DatabaseName \$databaseName -Purpose \$Purpose/);
  assert.match(wrapper, /Invoke-PdoSupabaseTestDatabaseManager -Action create -DatabaseName \$databaseName\r?\n\s+\$created = \$true\r?\n\s+\$env:PDO_TEST_DATABASE_URL = \$testDatabaseUrl/);
  assert.equal(/AfterDatabaseCleanup|lock-held/.test(wrapper), false);
  assert.match(wrapper, /ResultPath is required for standalone windows-dev-pooler harness calls/);
  assert.match(wrapper, /standalone windows-dev-pooler lane refuses ambient run context/);
  assert.match(wrapper, /redact-stdio/);
  assert.equal(/pdo-capture-|pdo-redact-/.test(wrapper), false);
  assert.match(wrapper, /\.pdo-harness-result-\$token\.safe\.json/);
  assert.equal(/\.raw\.json/.test(wrapper), false);
  assert.match(manager, /add_argument\("--purpose", default=""\)/);
  assert.match(manager, /create_test_database\(base_url, args\.database_name, lane=lane, purpose=args\.purpose\)/);
  assert.match(manager, /redact_sensitive_text\(str\(exc\)\)/);
});

test('receipt schema stays v1 while Tasker role custody uses one subordinate file', () => {
  assert.match(receiptHelper, /"schema_version": "pdo\.test-run-receipt\.v1"/);
  assert.match(receiptHelper, /ROLE_STATE_SCHEMA = "pdo\.harness-role-state\.v1"/);
  assert.match(receiptHelper, /ROLE_STATE_NAME = "tasker-role-state\.json"/);
  assert.match(receiptHelper, /def role_state_terminal_binding\(/);
  assert.match(receiptHelper, /def verify_role_state\(/);
  assert.match(receiptHelper, /sub\.add_parser\("verify-roles"\)/);
  assert.equal(/receipt\["roles"\]|receipt\.get\("roles"\)/.test(receiptHelper), false);
  assert.match(tasker, /def cleanup_tasker_roles\(/);
  assert.match(tasker, /def verify_connection_identity\(/);
  assert.match(tasker, /def validate_windows_tasker_target\(/);
  assert.match(tasker, /LiveRunLock\(run_dir\)/);
  assert.match(tasker, /active_run_lock_held/);
  assert.match(tasker, /database_not_terminal/);
  assert.match(tasker, /database_catalog_present/);
  assert.match(tasker, /pdo_tasker_runtime/);
  assert.match(tasker, /pdo_tasker_migrate/);
  assert.equal(/--lock-held|--AfterDatabaseCleanup/.test(tasker), false);
  assert.match(tasker, /blocked_preexisting_role/);
  assert.match(tasker, /create_ambiguous/);
  assert.match(tasker, /drop_ambiguous/);
  assert.match(tasker, /settled_failure/);
  assert.match(tasker, /LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS/);
  assert.match(tasker, /LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS/);
  assert.match(tasker, /VALID UNTIL '\{expiration\}'/);
  assert.match(tasker, /COMMENT ON ROLE \{role\} IS '\{owner_tag\}'/);
  assert.match(tasker, /GRANT USAGE ON SCHEMA tasker, tasker_authority TO \{runtime\}/);
  assert.match(tasker, /GRANT EXECUTE ON FUNCTION tasker_authority\.\{function\} TO \{runtime\}/);
});

test('Tasker Windows runner wires Phase A pooler and always-locking Phase B', () => {
  assert.match(taskerRunner, /\[ValidateSet\("direct", "windows-dev-pooler"\)\]/);
  assert.match(taskerRunner, /Invoke-WithPdoSupabaseTestDatabase -Purpose "tasker" -TestDatabaseLane "windows-dev-pooler"/);
  assert.match(taskerRunner, /Invoke-WithPdoSupabaseTestDatabase -Purpose "tasker" -TestDatabaseLane "direct"/);
  assert.match(taskerRunner, /cleanup-run --run-dir \$capturedRunDir --database \$capturedDatabaseName/);
  assert.match(taskerRunner, /tasker-role-cleanup-attempt-\$nonce\.json/);
  assert.match(taskerRunner, /--cleanup-attempt-json/);
  assert.match(taskerRunner, /if \(\$cleanupExit -eq 0 -and \(Test-Path -LiteralPath \$canonicalCleanupResultPath -PathType Leaf\)\)/);
  assert.match(taskerRunner, /combine-result", "--wrapper-result", \$combineWrapperPath/);
  assert.match(taskerRunner, /Write-PdoHarnessResult -ResultPath \$combineWrapperPath -Result \$fallbackWrapper/);
  assert.match(taskerRunner, /\$script:TaskerBodyCompleted = \$true/);
  assert.match(taskerRunner, /cleanup \$script:TaskerFixtureName/);
  assert.equal(/AfterDatabaseCleanup|lock-held/.test(taskerRunner), false);
  assert.match(tasker, /TASKER_PORTS = \(8845, 8846, 8847, 8848, 8806\)/);
  assert.match(tasker, /env\["PDO_TASKER_PORT"\] = "8845"/);
  assert.match(tasker, /env\["PDO_TASKER_LISTEN_ALL"\] = "0"/);
  assert.match(tasker, /tasker_env\["PDO_TASKER_PORT"\] = "8845"/);
  assert.match(tasker, /tasker_env\["PDO_TASKER_LISTEN_ALL"\] = "0"/);
  assert.match(tasker, /def _validate_windows_evidence_dir\(/);
  assert.match(tasker, /PDO_TASKER_EVIDENCE_DIR/);
  assert.match(tasker, /assert_tasker_ports_free/);
});

test('approved Windows commands and held runner bytes remain unchanged', () => {
  assert.equal(
    packageJson.scripts['test:api:windows-dev'],
    'sops exec-env secrets/dev/pdo-supabase.yaml "powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev/run-api-tests-on-postgres.ps1 -TestDatabaseLane windows-dev-pooler"',
  );
  assert.equal(
    sha256('scripts/dev/run-api-tests-on-postgres.ps1'),
    '19a6b61b90410246e4624d2d41096170fa970d759ec8dce2be11efa29bc08764',
  );
  const runner = read('scripts/dev/run-api-tests-on-postgres.ps1');
  assert.match(runner, /"windows-dev-db-gate"/);
  assert.match(runner, /TestDatabaseLane = "direct"/);
  assert.match(runner, /ValidateSet\("direct", "windows-dev-pooler"\)/);
  assert.match(runner, /Invoke-WithPdoSupabaseTestDatabase -Purpose \("api_" \+ \$Profile\) -Body/);
});
