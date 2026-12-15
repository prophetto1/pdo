// API surface governance gate for PDO.
// Keeps the checked-in route inventory and API surface docs syntactically
// coherent without needing a live database; full live-app parity remains in
// services/api/tests/test_endpoint_contract_registry.py.
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const fixturePath = path.join(repoRoot, 'services', 'api', 'tests', 'fixtures', 'endpoint_route_inventory.txt');
const standardPath = path.join(repoRoot, 'docs', 'api', 'STANDARD.md');
const playbookPath = path.join(repoRoot, 'docs', 'api', 'SLICE-PLAYBOOK.md');
const methods = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);

function readRoutes() {
  return readFileSync(fixturePath, 'utf8')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const index = line.indexOf(' ');
      assert.ok(index > 0, `route inventory line missing METHOD/path space: ${line}`);
      return { method: line.slice(0, index), path: line.slice(index + 1) };
    });
}

test('route inventory is well-formed, unique, and uses balanced typed placeholders', () => {
  const routes = readRoutes();
  assert.ok(routes.length > 0, 'route inventory must not be empty');
  const seen = new Set();
  for (const route of routes) {
    assert.ok(methods.has(route.method), `unsupported method in inventory: ${route.method} ${route.path}`);
    assert.ok(route.path.startsWith('/'), `route path must start with /: ${route.path}`);
    assert.doesNotMatch(route.path, /\s/, `route path must not contain whitespace: ${route.path}`);
    const key = `${route.method} ${route.path}`;
    assert.ok(!seen.has(key), `duplicate route inventory entry: ${key}`);
    seen.add(key);
    const open = (route.path.match(/\{/g) || []).length;
    const close = (route.path.match(/\}/g) || []).length;
    assert.equal(open, close, `unbalanced placeholder braces: ${route.path}`);
    for (const match of route.path.matchAll(/\{([^}]+)\}/g)) {
      assert.match(match[1], /^[a-z][a-z0-9_]*(:[a-z][a-z0-9_]*)?$/, `placeholder must be snake_case (optional path converter): ${route.path}`);
    }
    if (route.path.startsWith('/api/o/')) {
      assert.match(route.path, /^\/api\/o\/\{organization_public_id\}(\/|$)/, `organization-scoped route must use organization_public_id: ${route.path}`);
    }
    if (route.path.includes('/projects/')) {
      assert.match(route.path, /\/projects\/(\{project_public_id\}|[a-z][a-z0-9-]*)(\/|$)/, `project route must use project_public_id when project-scoped: ${route.path}`);
      if (route.path.includes('/projects/{')) {
        assert.match(route.path, /\/projects\/\{project_public_id\}(\/|$)/, `project route must use project_public_id: ${route.path}`);
      }
    }
  }
});

test('API surface standards and playbook are present and define disposition vocabulary', () => {
  for (const file of [standardPath, playbookPath]) {
    assert.ok(existsSync(file), `missing API surface document: ${file}`);
  }
  const standard = readFileSync(standardPath, 'utf8');
  const playbook = readFileSync(playbookPath, 'utf8');
  for (const status of ['canonical', 'internal', 'unmigrated', 'legacy']) {
    assert.match(standard, new RegExp(`\\\`${status}\\\``), `STANDARD must define disposition ${status}`);
  }
  assert.match(standard, /\/api\/o\/\{organization_public_id\}\/projects\/\{project_public_id\}/);
  assert.match(playbook, /worktree|primary checkout/i, 'playbook must state the checkout/worktree policy');
});
