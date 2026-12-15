#!/usr/bin/env node
/**
 * Emit src/styles/tokens.css from visual.manifest.json.
 */

import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const webRoot = join(__dirname, '../..')
const manifestPath = join(webRoot, 'src/config/visual.manifest.json')
const outPath = join(webRoot, 'src/styles/tokens.css')

const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))

if (!manifest.css?.header || !Array.isArray(manifest.css.sections)) {
  throw new Error('visual.manifest.json: missing css.header or css.sections')
}

const generatedBanner = `/*
 * GENERATED FILE — do not edit by hand.
 * Source: src/config/visual.manifest.json
 * Regenerate: pnpm --dir apps/web run manifest:emit
 */

`

const header = manifest.css.header.replace(
  /^\/\*[\s\S]*?\*\/\n*/,
  generatedBanner,
)

const body = manifest.css.sections.map((section) => section.content).join('')
const output = `${header}${body}`

writeFileSync(outPath, output, 'utf8')
console.log(`Wrote ${outPath}`)
