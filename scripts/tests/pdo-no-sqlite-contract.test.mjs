import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const scanRoots = [
  { dir: 'services/api/app', extensions: /\.py$/i },
  { dir: 'services/api/tests', extensions: /\.py$/i },
];
const allowlist = new Set([
  path.normalize('scripts/tests/pdo-no-sqlite-contract.test.mjs'),
  // Repository-bound agent-private-memory is a runtime adapter, not a product
  // database. Product persistence remains PostgreSQL-only.
  path.normalize('services/api/app/agent_identity/__init__.py'),
  path.normalize('services/api/app/agent_identity/home.py'),
  path.normalize('services/api/app/pdo_repository.py'),
  path.normalize('services/api/app/agent_identity/memory_locator.py'),
  path.normalize('services/api/app/runtime_invocation.py'),
  path.normalize('services/api/tests/test_acpx_backend.py'),
  path.normalize('services/api/tests/test_object_storage.py'),
  path.normalize('services/api/tests/test_runtime_invocation_options.py'),
  // The local-runtime daemon keeps non-secret delivery frames and cursors in
  // its own disposable SQLite runtime state; PostgreSQL remains authoritative.
  path.normalize('services/api/tests/test_local_runtime_gateway_system.py'),
  // PDO customization tests exercise repository-local `.pdo` agent memory.
  path.normalize('services/api/tests/test_pdo_customizations.py'),
]);
const allowedRuntimePrefixes = [
  // Director is the Python runtime-plane agent/session subsystem. Its
  // repository-bound session DB is agent-private runtime state, not product
  // persistence. Product-plane modules outside this home remain scanned.
  `${path.normalize('services/api/app/director')}${path.sep}`,
];

// These modules stay in the product scan. Each count admits only that many
// occurrences of the reviewed statement in the named file.
const privateJournalStatements = {
  'services/api/app/product_memory.py': {
    'import sqlite3': 1,
    'def _connect(self) -> sqlite3.Connection:': 1,
    'connection = sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True, timeout=10)': 1,
    'except sqlite3.Error as exc:': 2,
  },
  'services/api/tests/codex_product_memory_acceptance.py': {
    'SQLite journal and shared TypeScript Hindsight adapter. HTTP extraction is a': 1,
    'import sqlite3': 1,
    'with closing(sqlite3.connect(self.repository / ".pdo/agents/alpha/memory.db")) as connection:': 2,
  },
  'services/api/tests/product_memory_acceptance.py': {
    '"""Deterministic owning-runner acceptance with real SQLite and shared stdio provider.': 1,
    'import sqlite3': 1,
    'with closing(sqlite3.connect(database)) as connection:': 1,
    'with closing(sqlite3.connect(memory.database)) as connection:': 3,
    'with closing(sqlite3.connect(wrong)) as connection:': 1,
    'with closing(sqlite3.connect(runner._memory.database)) as connection:': 1,
    'with closing(sqlite3.connect(restarted._memory.database)) as connection:': 1,
  },
  'services/api/tests/test_agent_native_runtime_rebinding.py': {
    'import sqlite3': 1,
    'with sqlite3.connect(bundle.memory_db_path) as connection:': 1,
  },
};

function hasWholeFileException(relativePath) {
  const file = path.normalize(relativePath);
  return allowlist.has(file) || allowedRuntimePrefixes.some((prefix) => file.startsWith(prefix));
}

function sqliteViolations(relativePath, source) {
  if (!/sqlite/i.test(source)) return [];
  const file = relativePath.split(path.sep).join('/');
  const remaining = new Map(Object.entries(privateJournalStatements[file] ?? {}));
  const violations = [];
  for (const [index, line] of source.split(/\r?\n/).entries()) {
    if (!/sqlite/i.test(line)) continue;
    const statement = line.trim();
    const count = remaining.get(statement) ?? 0;
    if (count === 0) {
      violations.push(`${file}:${index + 1} references SQLite outside its reviewed private journal use`);
    } else {
      remaining.set(statement, count - 1);
    }
  }
  return violations;
}

test('product API does not reference SQLite outside the agent-private-memory adapter', () => {
  const violations = [];
  for (const abs of collectFiles()) {
    const rel = path.normalize(path.relative(repoRoot, abs));
    if (hasWholeFileException(rel)) {
      continue;
    }
    violations.push(...sqliteViolations(rel, fs.readFileSync(abs, 'utf8')));
  }
  assert.deepEqual(violations, []);
});

test('private journal references are bounded by file, statement, target and count', () => {
  const adapter = 'services/api/app/product_memory.py';
  const reviewedOpen = 'connection = sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True, timeout=10)';
  for (const file of Object.keys(privateJournalStatements)) {
    assert.equal(hasWholeFileException(file), false, `${file} must remain in the source scan`);
  }
  assert.equal(hasWholeFileException('services/api/app/stores/another_store.py'), false);
  assert.deepEqual(sqliteViolations(adapter, reviewedOpen), []);
  assert.equal(sqliteViolations(adapter, reviewedOpen + '\n' + reviewedOpen).length, 1);
  assert.equal(sqliteViolations(adapter, reviewedOpen.replace('self.database.as_uri()', '"file:project.db"')).length, 1);
  assert.equal(sqliteViolations(adapter, 'engine = create_engine("sqlite:///product.db")').length, 1);
  assert.equal(sqliteViolations('services/api/app/stores/another_store.py', reviewedOpen).length, 1);
  assert.equal(sqliteViolations('services/api/tests/product_memory_acceptance.py', reviewedOpen).length, 1);
  assert.equal(sqliteViolations('services/api/tests/test_agent_native_runtime_rebinding.py',
    'with sqlite3.connect(project_db) as connection:').length, 1);
});

function collectFiles() {
  const files = [];
  for (const root of scanRoots) {
    const abs = path.join(repoRoot, root.dir);
    if (!fs.existsSync(abs)) {
      continue;
    }
    walk(abs, root.extensions, files);
  }
  return files;
}

function walk(dir, extensions, out) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === 'node_modules' || entry.name === '__pycache__' || entry.name === 'dist') {
      continue;
    }
    const abs = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walk(abs, extensions, out);
    } else if (extensions.test(entry.name)) {
      out.push(abs);
    }
  }
}
