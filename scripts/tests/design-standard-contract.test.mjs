import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')

function read(relativePath) {
  return readFileSync(path.join(root, relativePath), 'utf8')
}

function cssBlock(source, selector) {
  const start = source.indexOf(selector)
  assert.notEqual(start, -1, `missing CSS block ${selector}`)
  const open = source.indexOf('{', start)
  assert.notEqual(open, -1, `missing opening brace for ${selector}`)
  let depth = 0
  for (let index = open; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1
    if (source[index] === '}') {
      depth -= 1
      if (depth === 0) return source.slice(open + 1, index)
    }
  }
  throw new Error(`unterminated CSS block ${selector}`)
}

function declarations(block) {
  return new Map(
    Array.from(block.matchAll(/--([\w-]+):\s*([^;]+);/g), ([, name, value]) => [
      name,
      value.trim(),
    ]),
  )
}

function normalize(value) {
  return value.trim().toLowerCase().replace(/\s+/g, ' ')
}

function assertColor(actual, expected, role) {
  assert.equal(
    normalize(actual),
    normalize(expected),
    `${role} drifted from the app-shell standard`,
  )
}

const standard = JSON.parse(read('apps/web/src/config/design-standard.json'))
const sidebar = standard.directed.sidebar
const nightSurface = standard.directed.night.content
const light = standard.approved.day
const chrome = standard.approved.chrome
const tokens = read('apps/web/src/styles/tokens.css')
const dark = declarations(cssBlock(tokens, '.dark {'))
const builtin = JSON.parse(read('apps/web/src/config/builtin-themes.json'))
const night = builtin.themes.find((theme) => theme.id === 'night')
assert.ok(night, 'builtin-themes.json must contain the night theme')

test('PDO Night keeps the shared PDO canvas and Lia content surfaces', () => {
  assertColor(dark.get('background'), standard.directed.night.canvas, '--background')
  assertColor(dark.get('surface-base'), standard.directed.night.canvas, '--surface-base')
  assertColor(dark.get('surface-content-page'), nightSurface.page, '--surface-content-page')
  assertColor(dark.get('surface-content-table'), nightSurface.table, '--surface-content-table')
  assertColor(dark.get('surface-content-header'), chrome.nightRailAndHeader, '--surface-content-header')
  assertColor(dark.get('surface-raised'), nightSurface.card, '--surface-raised')
  assertColor(dark.get('surface-overlay'), nightSurface.menu, '--surface-overlay')
  assertColor(dark.get('secondary'), nightSurface.inset, '--secondary')
  assertColor(dark.get('muted'), nightSurface.muted, '--muted')
  assertColor(dark.get('surface-field'), nightSurface.input, '--surface-field')
  assertColor(dark.get('border'), standard.directed.night.border, '--border')
  assertColor(dark.get('input'), standard.directed.night.controlBorder, '--input')
  assertColor(dark.get('accent'), 'rgba(255, 255, 255, 0.07)', '--accent')
  assertColor(dark.get('pdo-point'), standard.directed.point.background, '--pdo-point')
  assertColor(dark.get('bd-card'), nightSurface.card, '--bd-card')
  assertColor(dark.get('bd-muted'), nightSurface.muted, '--bd-muted')

  assert.equal(dark.get('card'), 'var(--surface-raised)')
  assert.equal(dark.get('popover'), 'var(--surface-overlay)')
})

test('the generated PDO night preset carries the same values', () => {
  for (const [token, expected, role] of [
    ['--background', standard.directed.night.canvas, 'night --background'],
    ['--surface-base', standard.directed.night.canvas, 'night --surface-base'],
    ['--surface-content-page', nightSurface.page, 'night --surface-content-page'],
    ['--surface-content-table', nightSurface.table, 'night --surface-content-table'],
    ['--surface-content-header', chrome.nightRailAndHeader, 'night --surface-content-header'],
    ['--surface-raised', nightSurface.card, 'night --surface-raised'],
    ['--surface-overlay', nightSurface.menu, 'night --surface-overlay'],
    ['--secondary', nightSurface.inset, 'night --secondary'],
    ['--muted', nightSurface.muted, 'night --muted'],
    ['--surface-field', nightSurface.input, 'night --surface-field'],
    ['--border', standard.directed.night.border, 'night --border'],
    ['--input', standard.directed.night.controlBorder, 'night --input'],
    ['--pdo-point', standard.directed.point.background, 'night --pdo-point'],
    ['--accent', 'rgba(255, 255, 255, 0.07)', 'night --accent'],
  ]) {
    assertColor(night.colors[token], expected, role)
  }
})

test('PDO navigation uses the inset shell widths and retains the compact rail', () => {
  const styles = read('apps/web/src/styles.css')
  const rail = read('apps/web/src/components/layout/PdoNavigationRail.tsx')
  const frame = declarations(cssBlock(styles, '[data-pdo-navigation-frame] {'))
  assert.equal(frame.get('pdo-navigation-expanded-width'), '224px')
  assert.equal(frame.get('pdo-navigation-compact-width'), `${sidebar.compactWidthPx}px`)
  assert.match(rail, /data-pdo-navigation-frame[^>]*data-overlay=\{narrow/)
})

test('PDO dialogs and fields consume the shared content roles', () => {
  const dialog = read('apps/web/src/components/ui/dialog.tsx')
  const alertDialog = read('apps/web/src/components/ui/alert-dialog.tsx')
  const input = read('apps/web/src/components/ui/input.tsx')
  const textarea = read('apps/web/src/components/ui/textarea.tsx')

  assert.match(dialog, /data-slot="dialog-content"[\s\S]*?bg-card/)
  assert.doesNotMatch(dialog, /data-slot="dialog-content"[\s\S]*?bg-background/)
  assert.match(alertDialog, /data-slot="alert-dialog-content"[\s\S]*?bg-card/)
  assert.doesNotMatch(alertDialog, /data-slot="alert-dialog-content"[\s\S]*?bg-popover/)
  for (const [source, role] of [[input, 'input'], [textarea, 'textarea']]) {
    assert.match(source, /dark:bg-\[var\(--surface-field\)\]/, `${role} must use the field surface`)
    assert.doesNotMatch(source, /dark:bg-input\/30/, `${role} still uses the old input wash`)
  }
})

test('PDO Day retains the shared semantic surface roles', () => {
  const day = builtin.themes.find(theme => theme.id === 'day')
  assert.ok(day, 'Day preset generated')
  for (const [name, expected] of [
    ['--background', light.canvas],
    ['--sidebar', light.rail],
    ['--surface-raised', light.card],
    ['--surface-content-page', light.page],
    ['--surface-content-table', light.table],
    ['--surface-overlay', light.menu],
    ['--surface-content-header', light.header],
    ['--pdo-point', light.point.background],
  ]) assertColor(day.colors[name], expected, 'Day ' + name)
  assertColor(dark.get('surface-content-header'), chrome.nightRailAndHeader, 'Night header')
  assertColor(dark.get('surface-content-table'), nightSurface.table, 'Night table')
  assertColor(dark.get('pdo-point'), standard.directed.point.background, 'Night action')
})

test('PDO uses the sidebar layout mark and a borderless 32px top row', () => {
  const rail = read('apps/web/src/components/layout/PdoNavigationRail.tsx')
  const header = read('apps/web/src/components/layout/PdoPrimaryHeader.tsx')
  const styles = read('apps/web/src/styles.css')
  const frame = declarations(cssBlock(styles, '.pdo-app-shell[data-shell-frame] {'))
  assert.equal(frame.get('shell-header-height'), '32px')
  assert.equal(frame.get('shell-header-gap'), '4px')
  assert.equal(frame.get('shell-stage-inset'), '12px')
  assert.equal(frame.get('shell-stage-radius'), '8px')
  assert.match(cssBlock(styles, '.pdo-primary-header {'), /height:\s*var\(--shell-header-height\)/)
  assert.match(read('apps/web/src/components/layout/AppShell.tsx'), /<PdoPrimaryHeader\b/)
  assert.ok(rail.includes('d="' + standard.approved.sidebarToggle.icon.dividerPath + '"'))
  assert.match(rail, /data-sidebar-brand-row[\s\S]*?data-primary-sidebar-toggle/)
  assert.doesNotMatch(header, /PrimaryNavigationToggleSlot|\bborder-b\b/)
})
