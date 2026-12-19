#!/usr/bin/env node
/**
 * verify-shipped-tokens.mjs — prove the shipped CSS matches generated tokens.css.
 *
 * Static pass: hand-written CSS (styles.css + styles/*.css except tokens.css)
 * must not declare a token name that the generated tokens.css owns, outside a
 * short documented allowlist.
 *
 * Dynamic pass: in headless Chromium, compare computed custom properties on a
 * representative DOM between (A) generated tokens.css only and (B) the full
 * shipped stack (imports + tokens.css + hand CSS) for every theme and the
 * 1440 / 1024 / 1023 / 768 / 390 widths. Any computed value that changes when
 * hand CSS is added is a hand override and fails the check.
 *
 * Run: node apps/web/scripts/visual-manifest/verify-shipped-tokens.mjs [--static-only]
 */

import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const webRoot = join(__dirname, '../..')
const srcRoot = join(webRoot, 'src')

const tokensPath = join(srcRoot, 'styles/tokens.css')
const handFiles = [
  'styles.css',
  'styles/untitledui-theme.css',
  'styles/vscode-agents-tokens.css',
  'styles/material-symbols.css',
]

/**
 * Documented exceptions — hand CSS that names a manifest-owned token on purpose.
 * - untitledui-theme.css --font-display/--font-mono: inside @theme (Tailwind
 *   utility vocabulary alias, not a :root token declaration).
 * - styles.css --font-sans: inside @theme inline (Tailwind utility mapping).
 * - styles.css --surface-content-page: scoped stage surface remap
 *   (.pdo-app-shell[data-shell-frame] .pdo-app-shell-stage).
 */
const ALLOWED_HAND_TOKEN_NAMES = {
  'styles/untitledui-theme.css': new Set(['--font-display', '--font-mono']),
  'styles.css': new Set(['--font-sans', '--surface-content-page']),
}
// Scoped stage surface remap (styles.css .pdo-app-shell[data-shell-frame] .pdo-app-shell-stage)
// and its descendants inherit it by design.
const ALLOWED_DYNAMIC_DIFFS = new Set([
  'stage::--surface-content-page',
  'stage-child::--surface-content-page',
])

const tokensCss = readFileSync(tokensPath, 'utf8').replace(/\r\n/g, '\n')
const tokenNames = [...new Set([...tokensCss.matchAll(/^\s*(--[a-z0-9-]+)\s*:/gm)].map((m) => m[1]))]

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, '')
}

// ── Static pass ────────────────────────────────────────────────────────────
let staticFailures = 0
for (const rel of handFiles) {
  const source = stripComments(readFileSync(join(srcRoot, rel), 'utf8').replace(/\r\n/g, '\n'))
  const declared = [...new Set([...source.matchAll(/^\s*(--[a-z0-9-]+)\s*:/gm)].map((m) => m[1]))]
  const allowed = ALLOWED_HAND_TOKEN_NAMES[rel] ?? new Set()
  const collisions = declared.filter((name) => tokenNames.includes(name) && !allowed.has(name))
  if (collisions.length > 0) {
    staticFailures += 1
    console.error(`STATIC FAIL ${rel}: declares manifest-owned token(s): ${collisions.join(', ')}`)
  }
}
if (staticFailures === 0) {
  console.log(`STATIC OK — no hand CSS declares manifest-owned token names outside the ${Object.values(ALLOWED_HAND_TOKEN_NAMES).reduce((sum, set) => sum + set.size, 0)} documented exceptions`)
}

// --static-only: run the static pass and skip the headless-Chromium pass.
// The build/CI path uses this where no Playwright browser is installed; run
// without the flag locally (or in CI after `pnpm exec playwright install chromium`)
// for the full computed-token comparison.
if (process.argv.includes('--static-only')) {
  console.log('STATIC ONLY — dynamic pass skipped by --static-only')
  process.exit(staticFailures > 0 ? 1 : 0)
}

// ── Dynamic pass ───────────────────────────────────────────────────────────
function buildFlatShippedCss() {
  const styles = readFileSync(join(srcRoot, 'styles.css'), 'utf8').replace(/\r\n/g, '\n')
  const lines = styles.split('\n')
  const localImports = []
  const body = []
  for (const line of lines) {
    const local = line.match(/@import\s+["']\.\/styles\/([^"']+)["'];?/)
    if (local) {
      localImports.push(local[1])
      continue
    }
    if (/^@import\s+["'](tailwindcss|tw-animate-css)["'];?/.test(line)) continue
    if (/^@plugin\s/.test(line) || /^@source\s/.test(line)) continue
    body.push(line)
  }
  const imported = localImports
    .map((file) => readFileSync(join(srcRoot, 'styles', file), 'utf8').replace(/\r\n/g, '\n'))
    .join('\n')
  return `${imported}\n${body.join('\n')}`
}

const shippedCss = buildFlatShippedCss()

const THEMES = [
  ['day', ''],
  ['night', 'dark'],
  ['catppuccin', 'dark catppuccin'],
  ['ember', 'dark ember'],
  ['graphite', 'dark graphite'],
]
const WIDTHS = [1440, 1024, 1023, 768, 390]
const ELEMENT_IDS = ['shell', 'child', 'stage', 'stage-child', 'rail', 'row', 'outside']

function fixtureHtml(css) {
  return `<!doctype html><html><head><meta charset="utf-8"><style>${css}</style></head>
<body>
  <div class="pdo-app-shell" data-shell-frame id="shell">
    <div id="child">
      <div class="pdo-app-shell-stage" id="stage"><div id="stage-child">stage</div></div>
      <aside class="pdo-navigation-rail" data-expanded="true" id="rail">
        <div class="pdo-rail-row" id="row">Inbox</div>
      </aside>
    </div>
  </div>
  <div id="outside">outside</div>
</body></html>`
}

const collect = (names) => {
  const out = {}
  for (const id of ['html', 'shell', 'child', 'stage', 'stage-child', 'rail', 'row', 'outside']) {
    const el = id === 'html' ? document.documentElement : document.getElementById(id)
    const cs = getComputedStyle(el)
    const row = {}
    for (const name of names) row[name] = cs.getPropertyValue(name).trim()
    out[id] = row
  }
  return out
}

async function measureAll(chromium) {
  const browser = await chromium.launch()
  const results = {}
  for (const [variant, css] of [
    ['generated', tokensCss],
    ['shipped', shippedCss],
  ]) {
    const page = await browser.newPage()
    await page.setContent(fixtureHtml(css), { waitUntil: 'load' })
    results[variant] = {}
    for (const [theme, htmlClass] of THEMES) {
      await page.evaluate((value) => {
        document.documentElement.className = value
      }, htmlClass)
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 })
        results[variant][`${theme}@${width}`] = await page.evaluate(collect, tokenNames)
      }
    }
    await page.close()
  }
  await browser.close()
  return results
}

async function main() {
  let chromium
  try {
    ;({ chromium } = await import('@playwright/test'))
  } catch {
    console.error('DYNAMIC SKIP — @playwright/test is not available in this environment')
    process.exit(staticFailures > 0 ? 1 : 0)
  }

  const results = await measureAll(chromium)
  let dynamicFailures = 0
  let cells = 0
  const diffs = new Map()

  for (const view of Object.keys(results.generated)) {
    const generated = results.generated[view]
    const shipped = results.shipped[view]
    for (const id of Object.keys(generated)) {
      for (const name of tokenNames) {
        cells += 1
        const before = generated[id][name]
        const after = shipped[id][name]
        if (before === after) continue
        const key = `${id}::${name}`
        if (!ALLOWED_DYNAMIC_DIFFS.has(key)) {
          dynamicFailures += 1
          diffs.set(key, (diffs.get(key) ?? 0) + 1)
        }
      }
    }
  }

  if (dynamicFailures > 0) {
    for (const [key, count] of diffs) {
      console.error(`DYNAMIC FAIL ${key} — computed value differs between generated-only and shipped CSS (${count} views)`)
    }
  } else {
    console.log(`DYNAMIC OK — computed token values equal between generated-only and shipped CSS (${Object.keys(results.generated).length} views x ${ELEMENT_IDS.length + 1} elements x ${tokenNames.length} tokens = ${cells} cells; ${ALLOWED_DYNAMIC_DIFFS.size} documented exception)`)
  }

  process.exit(staticFailures + dynamicFailures > 0 ? 1 : 0)
}

main().catch((error) => {
  console.error(error)
  process.exit(1)
})
