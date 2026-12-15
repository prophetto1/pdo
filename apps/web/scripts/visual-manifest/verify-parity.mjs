#!/usr/bin/env node
/**
 * Verify emitted tokens.css matches the manifest (structural parity).
 * Compares normalized content: ignores the file header and Git's LF/CRLF conversion.
 */

import { readFileSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { execFileSync } from 'node:child_process'

const __dirname = dirname(fileURLToPath(import.meta.url))
const webRoot = join(__dirname, '../..')
const tokensPath = join(webRoot, 'src/styles/tokens.css')
const manifestPath = join(webRoot, 'src/config/visual.manifest.json')

const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))

function stripTopComment(content) {
  return content.replace(/\r\n/g, '\n').replace(/^\/\*[\s\S]*?\*\/\n/, '')
}

function emitToString() {
  const header = manifest.css.header
  const body = manifest.css.sections.map((section) => section.content).join('')
  return `${header}${body}`
}

const current = readFileSync(tokensPath, 'utf8')
const emitted = emitToString()

const currentBody = stripTopComment(current)
const emittedBody = stripTopComment(emitted)

if (currentBody === emittedBody) {
  console.log('PARITY OK — manifest emit matches tokens.css (body)')
  process.exit(0)
}

const tempDir = mkdtempSync(join(tmpdir(), 'manifest-parity-'))
try {
  const a = join(tempDir, 'current.css')
  const b = join(tempDir, 'emitted.css')
  writeFileSync(a, currentBody, 'utf8')
  writeFileSync(b, emittedBody, 'utf8')
  try {
    execFileSync('git', ['diff', '--no-index', '--stat', a, b], { stdio: 'inherit' })
  } catch {
    // git diff exits 1 when files differ
  }
  console.error('PARITY FAILED — tokens.css body differs from manifest emit')
  process.exit(1)
} finally {
  rmSync(tempDir, { recursive: true, force: true })
}
