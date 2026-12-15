// Dump each theme preset section from visual.manifest.json to %TEMP% for inspection.
import { readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const manifestPath = new URL('../src/config/visual.manifest.json', import.meta.url)
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
for (const section of manifest.css.sections) {
  if (!section.id.startsWith('preset-')) continue
  writeFileSync(join(tmpdir(), `pdo_preset_${section.id}.css`), section.content, 'utf8')
  console.log(`${section.id}: ${section.content.length} chars -> %TEMP%\\pdo_preset_${section.id}.css`)
}
