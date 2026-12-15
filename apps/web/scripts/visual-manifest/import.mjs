#!/usr/bin/env node
/**
 * Import legacy visual sources into visual.manifest.json (single source of truth).
 *
 * Inputs (legacy bootstrap fixtures — not runtime sources):
 *   - scripts/visual-manifest/fixtures/design-system.json
 *   - scripts/visual-manifest/fixtures/default.theme.json
 *   - src/styles/tokens.css (initial css section import only)
 *
 * Output:
 *   - src/config/visual.manifest.json
 */

import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { mergeTypographyRoles } from './lib/merge-typography.mjs'
import { splitTokensCss } from './lib/split-tokens-css.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
const webRoot = join(__dirname, '../..')
const configDir = join(webRoot, 'src/config')
const stylesDir = join(webRoot, 'src/styles')

const tokensCss = readFileSync(join(stylesDir, 'tokens.css'), 'utf8')
const fixturesDir = join(__dirname, 'fixtures')
const designSystem = JSON.parse(readFileSync(join(fixturesDir, 'design-system.json'), 'utf8'))
const defaultTheme = JSON.parse(readFileSync(join(fixturesDir, 'default.theme.json'), 'utf8'))

const { header, sections } = splitTokensCss(tokensCss)
const typographyRoles = mergeTypographyRoles(designSystem, defaultTheme)

const manifest = {
  $schema: './visual.manifest.schema.json',
  version: 1,
  id: 'pdo-builtin',
  label: 'Product Development Operations',
  description:
    'Single source of truth for visual tokens, typography, and theme presets. tokens.css is generated from this file.',
  fonts: designSystem.fontFamilies,
  typography: {
    roles: typographyRoles,
  },
  presets: [
    {
      id: 'day',
      label: 'Day',
      description: 'Light token palette',
      colorScheme: 'light',
      htmlClasses: [],
      cssSectionId: 'preset-day',
    },
    {
      id: 'night',
      label: 'Night',
      description: 'Default dark token palette',
      colorScheme: 'dark',
      htmlClasses: ['dark'],
      cssSectionId: 'preset-night',
      default: true,
    },
    {
      id: 'catppuccin',
      label: 'Catppuccin',
      description: 'Mocha token palette',
      colorScheme: 'dark',
      htmlClasses: ['dark', 'catppuccin'],
      cssSectionId: 'preset-catppuccin',
    },
    {
      id: 'ember',
      label: 'Ember',
      description: 'Warm dark token palette',
      colorScheme: 'dark',
      htmlClasses: ['dark', 'ember'],
      cssSectionId: 'preset-ember',
    },
    {
      id: 'graphite',
      label: 'Graphite',
      description: 'Achromatic gray dark palette',
      colorScheme: 'dark',
      htmlClasses: ['dark', 'graphite'],
      cssSectionId: 'preset-graphite',
    },
  ],
  css: {
    header,
    sections,
  },
}

const outPath = join(configDir, 'visual.manifest.json')
writeFileSync(outPath, `${JSON.stringify(manifest, null, 2)}\n`, 'utf8')
console.log(`Wrote ${outPath}`)
console.log(`  fonts: ${Object.keys(manifest.fonts).length} slots`)
console.log(`  typography roles: ${Object.keys(manifest.typography.roles).length}`)
console.log(`  css sections: ${manifest.css.sections.length}`)
