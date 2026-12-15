// One-shot: retheme PDO day/night presets to VS Code Light/Dark Modern values.
// Edits src/config/visual.manifest.json section content in place, then the
// repo's own `manifest:emit` regenerates tokens.css. Delete after use.
import { readFileSync, writeFileSync } from 'node:fs'

const manifestPath = new URL('../src/config/visual.manifest.json', import.meta.url)
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))

const edits = {
  // VS Code Dark Modern (workbench theme values)
  'preset-night': {
    '--surface-base': '#181818',        // sideBar/titleBar/activityBar background
    '--surface-sunken': '#141414',      // wells, inset tracks (darker than chrome)
    '--surface-raised': '#1f1f1f',      // editor.background
    '--surface-overlay': '#202020',     // editorWidget.background
    '--surface-hover': '#2a2d2e',       // list.hoverBackground
    '--background': '#1f1f1f',
    '--foreground': '#cccccc',
    '--secondary': '#313131',           // secondaryButton.background
    '--muted': '#202020',
    '--accent': '#2a2d2e',
    '--border': '#2b2b2b',
    '--border-strong': '#454545',       // widget border
    '--divider': '#252526',             // classic VS Code panel border
    '--input': '#3c3c3c',               // input.border
    '--primary': '#0078d4',             // button.background / focusBorder
    '--ring': 'color-mix(in oklab, var(--primary) 60%, transparent)',
    '--ink-2': '#b4b4b4',
    '--ink-3': '#9d9d9d',               // descriptionForeground
    '--ink-4': '#7f7f7f',
    '--border-hairline': 'rgba(255, 255, 255, 0.07)',
    '--sidebar': '#181818',
    '--sidebar-primary': '#0078d4',
    '--sidebar-accent': '#202020',
    '--sidebar-hover': '#2a2d2e',
    '--sidebar-active': '#04395e',      // list.activeSelectionBackground
    '--sidebar-border': '#2b2b2b',
    '--bd-brand': '#0078d4',
    '--brand': 'var(--bd-brand)',
    '--brand-2': '#4daafc',             // textLink.foreground (dark)
    '--brand-bg': 'rgba(0, 120, 212, 0.16)',
    '--brand-text': '#4daafc',
  },
  // VS Code Light Modern
  'preset-day': {
    '--surface-base': '#f8f8f8',
    '--surface-sunken': '#ececec',
    '--surface-raised': '#ffffff',
    '--surface-overlay': '#ffffff',
    '--surface-hover': '#e8e8e8',       // list.hoverBackground
    '--background': '#ffffff',
    '--foreground': '#3b3b3b',
    '--secondary': '#f2f2f2',
    '--muted': '#f2f2f2',
    '--accent': '#e8e8e8',
    '--border': '#e5e5e5',
    '--border-strong': '#cecece',
    '--divider': '#ebebeb',
    '--input': '#cecece',               // input.border
    '--primary': '#0078d4',
    '--ring': 'color-mix(in oklab, var(--primary) 60%, transparent)',
    '--ink-2': '#4a4b4f',
    '--ink-3': '#616161',               // descriptionForeground
    '--ink-4': '#8a8a8a',
    '--border-hairline': 'rgba(0, 0, 0, 0.08)',
    '--sidebar': '#f8f8f8',
    '--sidebar-primary': '#0078d4',
    '--sidebar-accent': '#f0f0f0',
    '--sidebar-hover': '#e8e8e8',
    '--sidebar-active': '#cce5f8',      // list.activeSelectionBackground
    '--sidebar-border': '#e5e5e5',
    '--bd-brand': '#0078d4',
    '--brand': 'var(--bd-brand)',
    '--brand-2': '#005fb8',             // focusBorder (light)
    '--brand-bg': 'rgba(0, 120, 212, 0.12)',
    '--brand-text': '#005fb8',
  },
  // VS Code control geometry (theme-independent scales section)
  scales: {
    '--radius': '0.25rem',         // 4px (tailwind sm=0 md=2px lg=4px)
    '--radius-control': '0.125rem', // 2px — VS Code buttons/inputs
    '--radius-card': '0.25rem',     // 4px
  },
}

const replaceInCss = (css, tokens) => {
  const report = []
  for (const [name, value] of Object.entries(tokens)) {
    const re = new RegExp(`(${name.replace(/[-]/g, '\\-')}\\s*:)([^;]+)(;)`, 'g')
    let count = 0
    css = css.replace(re, (_m, pre, _old, post) => {
      count++
      return `${pre} ${value}${post}`
    })
    report.push(`${name}: ${count}`)
  }
  return { css, report }
}

for (const section of manifest.css.sections) {
  const tokens = edits[section.id]
  if (!tokens) continue
  const { css, report } = replaceInCss(section.content, tokens)
  section.content = css
  console.log(`[${section.id}]`)
  const bad = report.filter((r) => r.endsWith(': 0'))
  console.log('  ' + report.join('\n  '))
  if (bad.length) {
    console.error(`MISSING TOKENS in ${section.id}: ${bad.join(', ')}`)
    process.exit(1)
  }
}

// Reorder the UI font stack so local Segoe UI (VS Code's workbench font) wins
// on Windows; Inter remains the bundled fallback elsewhere.
const primitives = manifest.css.sections.find((s) => s.id === 'primitives')
primitives.content = primitives.content.replace(
  /--font-ui\s*:\s*'Inter',\s*-apple-system,\s*BlinkMacSystemFont,\s*'Segoe UI',\s*sans-serif/,
  `--font-ui: 'Segoe UI', 'Inter', -apple-system, BlinkMacSystemFont, sans-serif`,
)

writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n')
console.log('manifest updated')
