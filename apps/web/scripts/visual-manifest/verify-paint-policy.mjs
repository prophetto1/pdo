#!/usr/bin/env node
/**
 * PDO G3 — Paint Policy v1 gate (twin of Lia's paint-policy-contract gate).
 *
 * Checks:
 *  - authenticated-scope alpha usage does not grow beyond
 *    apps/web/src/config/paint-policy-baseline.json;
 *  - paintPolicy registry is closed and uses the shared PDO/Lia effect ids;
 *  - every --effect-* token declared in the manifest effect-tokens section /
 *    generated tokens.css is registered (and registered tokens are declared);
 *  - untitledui-theme.css shadow tokens reference registered effect tokens
 *    with no literal alpha/hex values.
 *
 * Run: node apps/web/scripts/visual-manifest/verify-paint-policy.mjs
 *      node apps/web/scripts/visual-manifest/verify-paint-policy.mjs --write   (record baseline)
 *      node apps/web/scripts/visual-manifest/verify-paint-policy.mjs --root <dir> [--json]
 */
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  collectAuthenticatedAlphaUsage,
  collectPaintPolicyFailures,
  PAINT_BASELINE_PATH,
  readPaintBaseline,
  writePaintBaseline,
} from './lib/paint-policy-baseline.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const args = process.argv.slice(2)
const rootFlag = args.indexOf('--root')
const root = rootFlag !== -1 ? resolve(args[rootFlag + 1] ?? '.') : resolve(here, '../../../..')

if (args.includes('--write')) {
  const baseline = writePaintBaseline(root, collectAuthenticatedAlphaUsage(root))
  console.log(`wrote ${PAINT_BASELINE_PATH}`, JSON.stringify({ css: baseline.css, tsx: baseline.tsx }))
  process.exit(0)
}

const usage = collectAuthenticatedAlphaUsage(root)
const failures = collectPaintPolicyFailures(root)
let baseline = null
try {
  baseline = readPaintBaseline(root)
} catch {
  // reported in failures
}

if (args.includes('--json')) {
  console.log(JSON.stringify({ root, ok: failures.length === 0, usage, baseline, failures }, null, 2))
} else if (failures.length === 0) {
  console.log(
    `PAINT POLICY OK — registry closed (shared ids), shadow tokens registered, baseline not grown (css ${JSON.stringify(usage.css)} · tsx ${JSON.stringify(usage.tsx)})`,
  )
} else {
  for (const failure of failures) console.error(`PAINT POLICY FAIL — ${failure}`)
}
process.exit(failures.length > 0 ? 1 : 0)
