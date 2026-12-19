/**
 * Paint Policy v1 baseline + registry checks (PDO G3 gate, twin of Lia's
 * scripts/visual-manifest/lib/paint-policy-baseline.mjs).
 *
 * Policy: stable paint resolves to an opaque colour. Transparency is allowed
 * only through named effect tokens declared in the manifest `effect-tokens`
 * CSS section (generated into styles/tokens.css) and registered in
 * visual.manifest.json `paintPolicy.effects` under a shared PDO/Lia effect id.
 *
 * Two guarantees:
 * 1. Registry closure — every `--effect-*` token declared in the manifest
 *    effect-tokens section / generated tokens.css is registered under one of
 *    the shared effect ids, and paintPolicy uses only that shared vocabulary.
 * 2. Non-growing baseline — alpha-derived colour usage in PDO's authenticated
 *    product scope (hand-authored CSS + TS/TSX, generated tokens.css and
 *    public/auth/dev surfaces excluded) may only shrink from
 *    apps/web/src/config/paint-policy-baseline.json.
 *
 * Shadow tokens in styles/untitledui-theme.css must reference registered
 * effect tokens (no literal rgba/hex) — checked here as well.
 */
import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const PAINT_BASELINE_PATH = 'apps/web/src/config/paint-policy-baseline.json'
export const MANIFEST_PATH = 'apps/web/src/config/visual.manifest.json'
export const TOKENS_CSS_PATH = 'apps/web/src/styles/tokens.css'
export const UNTITLED_THEME_PATH = 'apps/web/src/styles/untitledui-theme.css'
export const EFFECT_TOKENS_SECTION_ID = 'effect-tokens'

/** Shared PDO/Lia effect-id vocabulary (lia/apps/web/src/config/styles.manifest.json paintPolicy.effects). */
export const PAINT_POLICY_SHARED_EFFECT_IDS = [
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

/** Shared ids PDO currently registers effect tokens under. */
export const REQUIRED_PDO_EFFECT_IDS = ['effect.elevation', 'effect.hairline.separator']

const GENERATED_CSS = new Set(['styles/tokens.css'])
const TSX_BOUNDARIES = [
  '/components/auth/',
  '/routes/landing.tsx',
  '/routes/login.tsx',
  '/routes/signup.tsx',
  '/routes/recover-password.tsx',
  '/routes/auth-complete.tsx',
  '/routes/board-rules-visual.tsx',
  '/routes/hq-control-tower-design.tsx',
]

export const BASELINE_KEYS = {
  css: ['colorMix', 'alphaColor', 'hex8', 'transparent'],
  tsx: ['slashOpacityUtilities', 'colorMix', 'literalAlphaColor'],
}

const CSS_ALPHA_RE = /rgba?\([^)]*\/\s*[0-9.]+%?\)|rgba\([^)]*,\s*0?\.\d+\s*\)|oklch\([^)]*\/\s*[0-9.]+%?\)|hsla?\([^)]*,\s*0?\.\d+\s*\)/g
const SLASH_OPACITY_RE = /\b(?:bg|text|border|ring|fill|stroke|from|to|via|outline|divide|placeholder|accent|caret|decoration|shadow|inset-shadow|inset-ring|ring-offset)-[a-z0-9-]+\/[0-9]{1,3}\b/g
const TSX_LITERAL_ALPHA_RE = /#[0-9a-fA-F]{8}\b|rgba\([^)]*,\s*0?\.\d+\s*\)/g
const LITERAL_ALPHA_OR_HEX_RE = /rgba?\([^)]*\/\s*[0-9.]+%?\)|rgba?\([^)]*,\s*0?\.\d+\s*\)|oklch\([^)]*\/\s*[0-9.]+%?\)|hsla?\([^)]*,\s*0?\.\d+\s*\)|#[0-9a-fA-F]{3,8}\b/
// Shadow declarations may contain literal geometry lengths only; any colour
// function or hex literal is a policy violation (colours must be registered
// --effect-elevation-color-* tokens).
const SHADOW_LITERAL_COLOUR_RE = /rgba?\(|hsla?\(|(?:oklch|oklab|lab|lch|color-mix)\(|#[0-9a-fA-F]{3,8}\b/
const SHADOW_COLOUR_TOKEN_RE = /^--effect-elevation-color-[a-z0-9-]+$/

function walk(directory, out = []) {
  for (const entry of readdirSync(directory)) {
    const absolute = join(directory, entry)
    if (statSync(absolute).isDirectory()) walk(absolute, out)
    else out.push(absolute.split(String.fromCharCode(92)).join('/'))
  }
  return out
}

function countMatches(text, regex) {
  return (text.match(regex) ?? []).length
}

export function collectAuthenticatedAlphaUsage(root) {
  const sourceRoot = join(root, 'apps/web/src').split(String.fromCharCode(92)).join('/')
  const files = walk(sourceRoot)
  const css = { colorMix: 0, alphaColor: 0, hex8: 0, transparent: 0 }
  const tsx = { slashOpacityUtilities: 0, colorMix: 0, literalAlphaColor: 0 }
  for (const file of files) {
    const relative = file.slice(sourceRoot.length + 1)
    const text = readFileSync(file, 'utf8')
    if (relative.endsWith('.css')) {
      if (GENERATED_CSS.has(relative)) continue
      css.colorMix += countMatches(text, /color-mix\(/g)
      css.alphaColor += countMatches(text, CSS_ALPHA_RE)
      css.hex8 += countMatches(text, /#[0-9a-fA-F]{8}\b/g)
      css.transparent += countMatches(text, /\btransparent\b/g)
      continue
    }
    if (!/\.(?:ts|tsx)$/.test(relative)) continue
    if (/\.test\.|\.spec\./.test(relative)) continue
    if (TSX_BOUNDARIES.some((boundary) => `/${relative}`.includes(boundary))) continue
    tsx.slashOpacityUtilities += countMatches(text, SLASH_OPACITY_RE)
    tsx.colorMix += countMatches(text, /color-mix\(/g)
    tsx.literalAlphaColor += countMatches(text, TSX_LITERAL_ALPHA_RE)
  }
  return { css, tsx }
}

export function readPaintBaseline(root) {
  return JSON.parse(readFileSync(join(root, PAINT_BASELINE_PATH), 'utf8'))
}

export function buildPaintBaseline(usage) {
  return {
    version: 1,
    policy: 'Paint Policy v1 (opaque stable paint + registered effects)',
    scope:
      'PDO authenticated product scope: apps/web/src hand-authored CSS (generated styles/tokens.css excluded) and TS/TSX (tests/specs and public/auth/dev surfaces excluded: components/auth; routes landing, login, signup, recover-password, auth-complete, board-rules-visual, hq-control-tower-design)',
    note: 'Non-growing baseline: counts may only decrease. Update this file only when removing or converting alpha usage.',
    recordedAt: new Date().toLocaleDateString('en-CA'),
    css: usage.css,
    tsx: usage.tsx,
  }
}

export function writePaintBaseline(root, usage) {
  writeFileSync(join(root, PAINT_BASELINE_PATH), `${JSON.stringify(buildPaintBaseline(usage), null, 2)}\n`, 'utf8')
  return buildPaintBaseline(usage)
}

export function readManifest(root) {
  return JSON.parse(readFileSync(join(root, MANIFEST_PATH), 'utf8'))
}

function effectTokensSectionContent(manifest) {
  return manifest.css?.sections?.find((section) => section.id === EFFECT_TOKENS_SECTION_ID)?.content ?? ''
}

/** `--effect-*` custom properties declared by the manifest's effect-tokens CSS section. */
export function declaredEffectTokensInManifest(manifest) {
  return [...new Set([...effectTokensSectionContent(manifest).matchAll(/(--effect-[a-z0-9-]+)\s*:/g)].map((m) => m[1]))].sort()
}

/** `--effect-*` custom properties declared in the generated tokens.css. */
export function declaredEffectTokensInTokensCss(root) {
  const css = readFileSync(join(root, TOKENS_CSS_PATH), 'utf8')
  return [...new Set([...css.matchAll(/^\s*(--effect-[a-z0-9-]+)\s*:/gm)].map((m) => m[1]))].sort()
}

/** Registered effect tokens from manifest paintPolicy.effects, in declaration order. */
export function registeredEffectTokens(manifest) {
  const effects = manifest.paintPolicy?.effects ?? {}
  return Object.entries(effects).flatMap(([id, effect]) => (Array.isArray(effect?.tokens) ? effect.tokens.map((token) => ({ id, token })) : [{ id, token: '<invalid tokens>' }]))
}

/** Shadow/drop-shadow declarations from untitledui-theme.css with literal-colour + token-ref extraction. */
export function shadowTokenDeclarations(root) {
  const source = readFileSync(join(root, UNTITLED_THEME_PATH), 'utf8').replace(/\r\n/g, '\n')
  const out = []
  for (const match of source.matchAll(/^\s*(--(?:shadow|drop-shadow)-[a-z0-9-]+)\s*:\s*([^;]+);/gm)) {
    const value = match[2].trim().replace(/\s+/g, ' ')
    out.push({
      name: match[1],
      value,
      hasLiteralAlpha: LITERAL_ALPHA_OR_HEX_RE.test(value),
      hasLiteralColour: SHADOW_LITERAL_COLOUR_RE.test(value),
      refs: [...value.matchAll(/var\((--[a-z0-9-]+)\)/g)].map((m) => m[1]),
    })
  }
  return out
}

/** Returns the list of policy failures; empty array means the gate passes. */
export function collectPaintPolicyFailures(root) {
  const failures = []
  const manifest = readManifest(root)

  // ── 1. non-growing baseline ───────────────────────────────────────────────
  let baseline = null
  try {
    baseline = readPaintBaseline(root)
  } catch (error) {
    failures.push(`paint baseline missing or unreadable at ${PAINT_BASELINE_PATH}: ${error.message}`)
  }
  const usage = collectAuthenticatedAlphaUsage(root)
  if (baseline) {
    for (const group of ['css', 'tsx']) {
      for (const key of BASELINE_KEYS[group]) {
        const limit = baseline[group]?.[key]
        if (typeof limit !== 'number') {
          failures.push(`paint baseline missing ${group}.${key}`)
          continue
        }
        const value = usage[group][key]
        if (value > limit) {
          failures.push(
            `${group}.${key} grew to ${value} (baseline ${limit}); convert the alpha usage to an opaque token or register an effect token`,
          )
        }
      }
    }
  }

  // ── 2. closed registry using the shared effect-id vocabulary ─────────────
  const policy = manifest.paintPolicy
  if (!policy || typeof policy !== 'object') {
    failures.push('visual.manifest.json missing paintPolicy registry')
  } else {
    if (policy.version !== 1) failures.push(`paintPolicy.version must be 1 (found ${JSON.stringify(policy.version)})`)
    if (typeof policy.name !== 'string' || !policy.name.trim()) failures.push('paintPolicy.name missing')
    if (typeof policy.rule !== 'string' || !policy.rule.trim()) failures.push('paintPolicy.rule missing')
    const effects = policy.effects && typeof policy.effects === 'object' ? policy.effects : null
    if (!effects) failures.push('paintPolicy.effects missing')
    else {
      const ids = Object.keys(effects)
      for (const id of ids) {
        if (!PAINT_POLICY_SHARED_EFFECT_IDS.includes(id)) failures.push(`paintPolicy.effects uses unknown effect id ${id} (not in the shared PDO/Lia vocabulary)`)
        const effect = effects[id]
        if (typeof effect?.purpose !== 'string' || !effect.purpose.trim()) failures.push(`paintPolicy.effects[${id}].purpose missing`)
        if (!Array.isArray(effect?.tokens)) failures.push(`paintPolicy.effects[${id}].tokens must be an array`)
      }
      for (const required of REQUIRED_PDO_EFFECT_IDS) {
        if (!ids.includes(required)) failures.push(`paintPolicy.effects missing required shared id ${required}`)
      }
      for (const token of effects['effect.elevation']?.tokens ?? []) {
        if (!SHADOW_COLOUR_TOKEN_RE.test(token)) failures.push(`effect.elevation may only register --effect-elevation-color-* tokens (found ${token})`)
      }
      const pending = policy.pendingSharedEffectIds ?? []
      if (!Array.isArray(pending)) failures.push('paintPolicy.pendingSharedEffectIds must be an array when present')
      else {
        for (const id of pending) {
          if (!PAINT_POLICY_SHARED_EFFECT_IDS.includes(id)) failures.push(`paintPolicy.pendingSharedEffectIds contains unknown id ${id}`)
          if (ids.includes(id)) failures.push(`paintPolicy.pendingSharedEffectIds lists ${id} but it is also registered`)
        }
        for (const id of ids) {
          if (!pending.includes(id) && !PAINT_POLICY_SHARED_EFFECT_IDS.includes(id)) failures.push(`unexpected effect id ${id}`)
        }
      }
    }
  }

  // ── 3. every declared --effect-* token is registered (and vice versa) ────
  const registered = registeredEffectTokens(manifest)
  const registeredSet = new Set(registered.map((entry) => entry.token))
  const declaredManifest = new Set(declaredEffectTokensInManifest(manifest))
  const declaredTokens = new Set(declaredEffectTokensInTokensCss(root))
  const seen = new Set()
  for (const entry of registered) {
    if (seen.has(entry.token)) failures.push(`effect token ${entry.token} registered more than once`)
    seen.add(entry.token)
  }
  for (const token of declaredManifest) if (!registeredSet.has(token)) failures.push(`unregistered effect token declared in manifest effect-tokens section: ${token}`)
  for (const token of declaredTokens) if (!registeredSet.has(token)) failures.push(`unregistered effect token declared in generated tokens.css: ${token}`)
  for (const token of registeredSet) {
    if (!declaredManifest.has(token)) failures.push(`registered effect token not declared in manifest effect-tokens section: ${token}`)
    if (!declaredTokens.has(token)) failures.push(`registered effect token not declared in generated tokens.css: ${token} (run manifest:emit)`)
  }
  if (declaredManifest.size === 0) failures.push('manifest effect-tokens section declares no --effect-* tokens')

  // ── 4. shadow tokens: literal geometry only + registered colour tokens ───
  const shadows = shadowTokenDeclarations(root)
  if (shadows.length === 0) failures.push(`no --shadow-* declarations found in ${UNTITLED_THEME_PATH}`)
  for (const shadow of shadows) {
    if (shadow.hasLiteralColour) {
      failures.push(`shadow token ${shadow.name} in ${UNTITLED_THEME_PATH} contains a literal colour (rgba/hex/colour function); use a registered --effect-elevation-color-* token`)
      continue
    }
    const shadowRefs = shadow.refs.filter((ref) => ref.startsWith('--shadow-'))
    const colourRefs = shadow.refs.filter((ref) => ref.startsWith('--effect-'))
    for (const token of shadowRefs) {
      if (!shadows.some((entry) => entry.name === token)) failures.push(`shadow token ${shadow.name} references unknown shadow token ${token}`)
    }
    const isComposition = shadowRefs.length > 0 && colourRefs.length === 0
    for (const token of colourRefs) {
      if (!SHADOW_COLOUR_TOKEN_RE.test(token)) {
        failures.push(`shadow token ${shadow.name} references ${token}; only registered --effect-elevation-color-* tokens are allowed in shadow values`)
      } else if (!registeredSet.has(token)) {
        failures.push(`shadow token ${shadow.name} references unregistered effect token ${token}`)
      }
    }
    if (!isComposition && colourRefs.length === 0) {
      failures.push(`shadow token ${shadow.name} in ${UNTITLED_THEME_PATH} must reference at least one registered --effect-elevation-color-* token (found ${shadow.value})`)
    }
  }

  return failures
}
