#!/usr/bin/env node
/**
 * Emit runtime JSON themes from visual.manifest.json preset CSS sections.
 */

import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { parseCssCustomProperties } from './lib/parse-css-custom-properties.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
const webRoot = join(__dirname, '../..')
const manifestPath = join(webRoot, 'src/config/visual.manifest.json')
const outPath = join(webRoot, 'src/config/builtin-themes.json')

const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))

if (!Array.isArray(manifest.presets) || !Array.isArray(manifest.css?.sections)) {
  throw new Error('visual.manifest.json: missing presets or css.sections')
}

const sectionById = new Map(manifest.css.sections.map((section) => [section.id, section.content]))

const allColorKeys = new Set()
const themes = manifest.presets.map((preset) => {
  const sectionContent = sectionById.get(preset.cssSectionId)
  if (!sectionContent) {
    throw new Error(`Missing css section for preset ${preset.id}: ${preset.cssSectionId}`)
  }

  const colors = parseCssCustomProperties(sectionContent)
  for (const key of Object.keys(colors)) {
    allColorKeys.add(key)
  }

  return {
    id: preset.id,
    label: preset.label,
    description: preset.description ?? preset.label,
    colorScheme: preset.colorScheme ?? 'light',
    htmlClasses: preset.htmlClasses ?? [],
    default: preset.default ?? false,
    colors,
  }
})

const output = {
  version: 1,
  source: 'src/config/visual.manifest.json',
  colorKeys: [...allColorKeys].sort(),
  themes,
}

writeFileSync(outPath, `${JSON.stringify(output, null, 2)}\n`, 'utf8')
console.log(`Wrote ${outPath} (${themes.length} themes, ${allColorKeys.size} color keys)`)
