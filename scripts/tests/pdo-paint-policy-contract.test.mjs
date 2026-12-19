/**
 * PDO G3 — Paint Policy v1 contract gate (PDO-CSS-LANE stage-2 carry-overs,
 * twin of Lia's tests/web/src/config/paint-policy-contract.test.ts).
 *
 * Policy: stable paint resolves to an opaque colour; transparency is allowed
 * only through named effect tokens declared in the manifest effect-tokens
 * section (generated into styles/tokens.css) and registered in
 * visual.manifest.json paintPolicy.effects under a shared PDO/Lia effect id.
 * Authenticated-scope alpha usage in hand-authored CSS/TSX/TS may only shrink
 * from apps/web/src/config/paint-policy-baseline.json.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  BASELINE_KEYS,
  collectAuthenticatedAlphaUsage,
  collectPaintPolicyFailures,
  declaredEffectTokensInManifest,
  declaredEffectTokensInTokensCss,
  PAINT_POLICY_SHARED_EFFECT_IDS,
  readManifest,
  readPaintBaseline,
  registeredEffectTokens,
  REQUIRED_PDO_EFFECT_IDS,
  shadowTokenDeclarations,
  writePaintBaseline,
  UNTITLED_THEME_PATH,
} from '../../apps/web/scripts/visual-manifest/lib/paint-policy-baseline.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const verifyScript = path.join(root, 'apps/web/scripts/visual-manifest/verify-paint-policy.mjs')
const manifest = readManifest(root)
const baseline = readPaintBaseline(root)

const EXPECTED_SHARED_IDS = [
  'effect.collectionShadow',
  'effect.diffTint',
  'effect.elevation',
  'effect.focusRing',
  'effect.hairline.separator',
  'effect.interaction',
  'effect.opacity',
  'effect.overlay.scrim',
  'effect.selection',
]

function withTempRoot(mutate) {
  const dir = mkdtempSync(path.join(tmpdir(), 'pdo-paint-policy-'))
  try {
    for (const relative of [
      'apps/web/src/config/visual.manifest.json',
      'apps/web/src/styles/tokens.css',
      UNTITLED_THEME_PATH,
    ]) {
      mkdirSync(path.dirname(path.join(dir, relative)), { recursive: true })
      copyFileSync(path.join(root, relative), path.join(dir, relative))
    }
    mkdirSync(path.join(dir, 'apps/web/src/lib'), { recursive: true })
    writeFileSync(path.join(dir, 'apps/web/src/lib/clean.tsx'), 'export const clean = "bg-primary text-foreground"\n', 'utf8')
    // Record a baseline from the clean fixture so any injected alpha is growth.
    writePaintBaseline(dir, collectAuthenticatedAlphaUsage(dir))
    mutate?.(dir)
    return dir
  } catch (error) {
    rmSync(dir, { recursive: true, force: true })
    throw error
  }
}

test('authenticated-scope alpha usage does not grow beyond the committed baseline', () => {
  const usage = collectAuthenticatedAlphaUsage(root)
  for (const group of ['css', 'tsx']) {
    for (const key of BASELINE_KEYS[group]) {
      const limit = baseline[group]?.[key]
      assert.equal(typeof limit, 'number', `paint baseline missing ${group}.${key}`)
      assert.ok(
        usage[group][key] <= limit,
        `${group}.${key} grew to ${usage[group][key]} (baseline ${limit}); convert the alpha usage to an opaque token or register an effect token`,
      )
    }
  }
  // The shadow conversion reduced the CSS alpha literal count (untitledui-theme.css shadows moved to effect tokens).
  assert.ok(baseline.css.alphaColor <= 5, `expected the converted baseline css.alphaColor <= 5, got ${baseline.css.alphaColor}`)
})

test('paintPolicy registry is closed and uses the shared PDO/Lia effect-id vocabulary', () => {
  assert.deepEqual([...PAINT_POLICY_SHARED_EFFECT_IDS].sort(), EXPECTED_SHARED_IDS)
  const policy = manifest.paintPolicy
  assert.ok(policy, 'visual.manifest.json missing paintPolicy')
  assert.equal(policy.version, 1)
  assert.ok(policy.name.trim().length > 0)
  assert.ok(policy.rule.trim().length > 0)

  const ids = Object.keys(policy.effects)
  for (const id of ids) assert.ok(EXPECTED_SHARED_IDS.includes(id), `paintPolicy.effects uses unknown effect id ${id}`)
  for (const required of REQUIRED_PDO_EFFECT_IDS) assert.ok(ids.includes(required), `paintPolicy.effects missing required shared id ${required}`)
  for (const id of policy.pendingSharedEffectIds ?? []) {
    assert.ok(EXPECTED_SHARED_IDS.includes(id), `pendingSharedEffectIds contains unknown id ${id}`)
    assert.ok(!ids.includes(id), `pendingSharedEffectIds lists ${id} but it is also registered`)
  }
  for (const id of ids) {
    const effect = policy.effects[id]
    assert.ok(effect.purpose.trim().length > 0, `${id}.purpose missing`)
    assert.ok(Array.isArray(effect.tokens), `${id}.tokens must be an array`)
  }

  const registered = registeredEffectTokens(manifest).map((entry) => entry.token)
  assert.equal(new Set(registered).size, registered.length, 'effect token registered more than once')
  assert.deepEqual([...new Set(registered)].sort(), declaredEffectTokensInManifest(manifest), 'registry must equal manifest effect-tokens declarations')
  assert.deepEqual([...new Set(registered)].sort(), declaredEffectTokensInTokensCss(root), 'registry must equal generated tokens.css effect tokens')
  assert.ok(registered.includes('--effect-hairline-ring'), 'existing --effect-hairline-ring token must be registered')
  assert.equal(registered.length, 13, 'expected 12 elevation colour tokens + 1 hairline ring token')
  const elevation = registered.filter((token) => token.startsWith('--effect-elevation-'))
  assert.equal(elevation.length, 12, 'expected 12 --effect-elevation-color-* tokens')
  for (const token of elevation) assert.match(token, /^--effect-elevation-color-[a-z0-9-]+$/, `${token} must be a colour token`)
  for (const token of [
    '--effect-elevation-color-black-a03',
    '--effect-elevation-color-black-a04',
    '--effect-elevation-color-black-a05',
    '--effect-elevation-color-black-a06',
    '--effect-elevation-color-black-a08',
    '--effect-elevation-color-black-a10',
    '--effect-elevation-color-black-a14',
    '--effect-elevation-color-black-a18',
    '--effect-elevation-color-slate-a03',
    '--effect-elevation-color-slate-a04',
    '--effect-elevation-color-slate-a08',
    '--effect-elevation-color-navy-a20',
  ]) assert.ok(elevation.includes(token), `missing elevation colour token ${token}`)

  const schema = JSON.parse(readFileSync(path.join(root, 'apps/web/src/config/visual.manifest.schema.json'), 'utf8'))
  assert.ok(schema.properties.paintPolicy, 'visual.manifest.schema.json must declare paintPolicy')
})

test('untitledui-theme.css shadow tokens keep literal geometry and reference registered colour tokens only', () => {
  const shadows = shadowTokenDeclarations(root)
  assert.equal(shadows.length, 15, 'expected 14 shadow tokens + --shadow-xs-skeuomorphic composition')
  const registered = new Set(registeredEffectTokens(manifest).map((entry) => entry.token))
  for (const shadow of shadows) {
    assert.equal(shadow.hasLiteralColour, false, `${shadow.name} still contains a literal colour: ${shadow.value}`)
    assert.equal(shadow.hasLiteralAlpha, false, `${shadow.name} still contains a literal alpha/hex value: ${shadow.value}`)
    const shadowRefs = shadow.refs.filter((ref) => ref.startsWith('--shadow-'))
    const colourRefs = shadow.refs.filter((ref) => ref.startsWith('--effect-'))
    for (const token of colourRefs) {
      assert.match(token, /^--effect-elevation-color-[a-z0-9-]+$/, `${shadow.name} may only reference --effect-elevation-color-* tokens`)
      assert.ok(registered.has(token), `${shadow.name} references unregistered token ${token}`)
    }
    if (shadowRefs.length === 0) assert.ok(colourRefs.length > 0, `${shadow.name} must reference a registered colour token`)
    else assert.equal(colourRefs.length, 0, `${shadow.name} composition must reference shadow tokens only`)
  }
  const shadowLg = shadows.find((entry) => entry.name === '--shadow-lg')
  assert.equal(
    shadowLg.value,
    '0px 12px 16px -4px var(--effect-elevation-color-black-a08), 0px 4px 6px -2px var(--effect-elevation-color-black-a03), 0px 2px 2px -1px var(--effect-elevation-color-black-a04)',
  )
  const themeSource = readFileSync(path.join(root, UNTITLED_THEME_PATH), 'utf8')
  assert.equal((themeSource.match(/rgba\(/g) ?? []).length, 0, 'untitledui-theme.css must carry no rgba() shadow literals')
  assert.equal((themeSource.match(/#[0-9a-fA-F]{3,8}\b/g) ?? []).length, 0, 'untitledui-theme.css must carry no hex literal (including comments)')
})

test('gate passes on the current tree and fails on synthetic violations', () => {
  assert.deepEqual(collectPaintPolicyFailures(root), [])

  // Clean fixture passes and the CLI exits 0.
  const clean = withTempRoot()
  try {
    assert.deepEqual(collectPaintPolicyFailures(clean), [])
    const ok = spawnSync(process.execPath, [verifyScript, '--root', clean], { encoding: 'utf8' })
    assert.equal(ok.status, 0, ok.stderr)
    assert.match(ok.stdout, /PAINT POLICY OK/)
  } finally {
    rmSync(clean, { recursive: true, force: true })
  }

  // Violation 1: a new slash-opacity utility in authenticated TSX grows the baseline.
  const growth = withTempRoot((dir) => {
    writeFileSync(path.join(dir, 'apps/web/src/lib/violation.tsx'), 'export const v = <div className="bg-primary/50" />\n', 'utf8')
  })
  try {
    const failures = collectPaintPolicyFailures(growth)
    assert.ok(failures.some((f) => /tsx\.slashOpacityUtilities grew to 1/.test(f)), failures.join('\n'))
    const failed = spawnSync(process.execPath, [verifyScript, '--root', growth], { encoding: 'utf8' })
    assert.equal(failed.status, 1)
    assert.match(failed.stderr, /PAINT POLICY FAIL — tsx\.slashOpacityUtilities grew/)
  } finally {
    rmSync(growth, { recursive: true, force: true })
  }

  // Violation 2: an unregistered --effect-* token in generated tokens.css.
  const rogue = withTempRoot((dir) => {
    const file = path.join(dir, 'apps/web/src/styles/tokens.css')
    writeFileSync(file, `${readFileSync(file, 'utf8')}\n:root {\n  --effect-rogue: rgba(0, 0, 0, 0.2);\n}\n`, 'utf8')
  })
  try {
    const failures = collectPaintPolicyFailures(rogue)
    assert.ok(failures.some((f) => /unregistered effect token declared in generated tokens\.css: --effect-rogue/.test(f)), failures.join('\n'))
  } finally {
    rmSync(rogue, { recursive: true, force: true })
  }

  // Violation 3: a literal rgba shadow colour put back into untitledui-theme.css.
  const literalShadow = withTempRoot((dir) => {
    const file = path.join(dir, UNTITLED_THEME_PATH)
    const source = readFileSync(file, 'utf8')
    const next = source.replace('var(--effect-elevation-color-black-a10)', 'rgba(0, 0, 0, 0.1)')
    assert.notEqual(next, source, 'fixture replacement did not apply')
    writeFileSync(file, next, 'utf8')
  })
  try {
    const failures = collectPaintPolicyFailures(literalShadow)
    assert.ok(failures.some((f) => /shadow token --shadow-(?:sm|md) in .* contains a literal colour/.test(f)), failures.join('\n'))
  } finally {
    rmSync(literalShadow, { recursive: true, force: true })
  }

  // Violation 5: a shadow referencing an unregistered colour token.
  const rogueColour = withTempRoot((dir) => {
    const file = path.join(dir, UNTITLED_THEME_PATH)
    const source = readFileSync(file, 'utf8')
    const next = source.replace('var(--effect-elevation-color-black-a08)', 'var(--effect-elevation-color-black-a99)')
    assert.notEqual(next, source, 'fixture replacement did not apply')
    writeFileSync(file, next, 'utf8')
  })
  try {
    const failures = collectPaintPolicyFailures(rogueColour)
    assert.ok(failures.some((f) => /references unregistered effect token --effect-elevation-color-black-a99/.test(f)), failures.join('\n'))
  } finally {
    rmSync(rogueColour, { recursive: true, force: true })
  }

  // Violation 4: an effect id outside the shared vocabulary in the registry.
  const unknownId = withTempRoot((dir) => {
    const file = path.join(dir, 'apps/web/src/config/visual.manifest.json')
    const json = JSON.parse(readFileSync(file, 'utf8'))
    json.paintPolicy.effects['effect.notShared'] = { purpose: 'synthetic', tokens: [] }
    writeFileSync(file, `${JSON.stringify(json, null, 2)}\n`, 'utf8')
  })
  try {
    const failures = collectPaintPolicyFailures(unknownId)
    assert.ok(failures.some((f) => /unknown effect id effect\.notShared/.test(f)), failures.join('\n'))
  } finally {
    rmSync(unknownId, { recursive: true, force: true })
  }
})
