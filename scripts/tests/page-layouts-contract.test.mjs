import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

import { checkPageLayouts } from '../check-page-layouts.mjs'

const schema = JSON.parse(fs.readFileSync(fileURLToPath(new URL('../../apps/web/src/config/page-layouts.schema.json', import.meta.url)), 'utf8'))

function fixture() {
  return {
    schema,
    registry: {
      version: 1,
      recipes: { registry: { maxWidthToken: '--shell-table-content-max' } },
      pages: { projects: { source: 'src/routes/projects.tsx', shell: 'product', recipe: 'registry', components: ['ProjectsPage'], inventory: ['P05'], status: 'ready' } },
      exceptions: {},
    },
    manifest: { css: { sections: [{ content: ':root { --shell-table-content-max: 1200px; }' }] } },
    files: {
      'src/main.tsx': 'import ProjectsPage from "./routes/projects"; const routes = [{ path: "/projects", element: <ProjectsPage /> }]',
      'src/routes/projects.tsx': 'export default function ProjectsPage() { return <PageFrame pageId="projects"><h1>Projects</h1></PageFrame> }',
      'src/styles.css': '[data-slot="scroll-area-content"] { min-width: 0; }',
    },
  }
}

function codes(input) { return checkPageLayouts(input).map((error) => error.code) }

test('accepts a governed page with a resolved route and token', () => {
  assert.deepEqual(checkPageLayouts(fixture()), [])
})

test('catches a new mounted page even when its file exists', () => {
  const input = fixture()
  input.files['src/main.tsx'] += '; const extra = { element: <UnregisteredPage /> }'
  input.files['src/routes/new-page.tsx'] = 'export default function UnregisteredPage() { return <main /> }'
  assert.ok(codes(input).includes('unregistered-route'))
})

test('catches route import ownership drift behind the same component name', () => {
  const input = fixture()
  input.files['src/main.tsx'] = input.files['src/main.tsx'].replace('./routes/projects', './routes/replacement')
  input.files['src/routes/replacement.tsx'] = 'export default function ProjectsPage() { return <main /> }'
  assert.ok(codes(input).includes('route-owner-drift'))
})

test('rejects unresolved and duplicated page-cap tokens', () => {
  const unknown = fixture()
  unknown.registry.recipes.registry.maxWidthToken = '--missing-cap'
  assert.ok(codes(unknown).includes('unknown-token'))
  const duplicate = fixture()
  duplicate.files['src/styles.css'] += ':root { --shell-table-content-max: 1100px; }'
  assert.ok(codes(duplicate).includes('duplicate-token'))
})

test('rejects unmanaged width, gutters and style overrides at a PageFrame', () => {
  for (const override of ['className="max-w-[720px]"', 'className="sm:px-3"', 'style={{maxWidth:720}}', '{...props}']) {
    const input = fixture()
    input.files['src/routes/projects.tsx'] = input.files['src/routes/projects.tsx'].replace('pageId="projects"', `pageId="projects" ${override}`)
    assert.ok(codes(input).includes('frame-override'), override)
  }
})

test('does not misclassify prose measures, bubbles or semantic borders as page caps', () => {
  const input = fixture()
  input.files['src/routes/projects.tsx'] = input.files['src/routes/projects.tsx'].replace('<h1>Projects</h1>', '<p className="max-w-[62ch] [padding:0]!">Text</p><section className="max-w-[85%] rounded-lg border">Bubble</section>')
  assert.deepEqual(checkPageLayouts(input), [])
})

test('rejects important utilities and arbitrary geometry properties only on the frame', () => {
  for (const utility of [
    '[max-width:720px]!', '![max-width:720px]', '[padding:0]!',
    '[--page-frame-max:720px]!', 'grid-cols-2!', 'sm:!px-0',
    'lg:[padding-inline:0]!', '[&]:max-w-[720px]!', 'sm:!grid-cols-2',
    '[inline-size:200px]', '[margin-inline:0]', '[display:flex]',
    '[--shell-table-content-max:400px]', '-mx-4!',
  ]) {
    const input = fixture()
    input.files['src/routes/projects.tsx'] = input.files['src/routes/projects.tsx'].replace('pageId="projects"', `pageId="projects" className="${utility}"`)
    assert.ok(codes(input).includes('frame-override'), utility)
  }
  const allowed = fixture()
  allowed.files['src/routes/projects.tsx'] = allowed.files['src/routes/projects.tsx'].replace('pageId="projects"', 'pageId="projects" className="text-foreground [color:red]"')
  assert.deepEqual(checkPageLayouts(allowed), [])
})

test('rejects a broad viewport child rule while allowing the owned content slot', () => {
  for (const selector of ['[data-slot="scroll-area-viewport"] > div', "[data-slot='scroll-area-viewport'] > *", '[data-slot=scroll-area-viewport]>div']) {
    const input = fixture()
    input.files['src/styles.css'] += `${selector} { display:block!important; }`
    assert.ok(codes(input).includes('broad-scroll-selector'), selector)
  }
})

test('allows a documented workspace exception and requires its reason', () => {
  const input = fixture()
  input.registry.exceptions.workbench = { source: 'src/routes/workbench.tsx', shell: 'workspace', components: ['WorkbenchPage'], inventory: ['W01'], reason: 'Resizable workspace with independent pane geometry.' }
  input.files['src/routes/workbench.tsx'] = 'export default function WorkbenchPage() { return <div className="max-w-[85%]" /> }'
  input.files['src/main.tsx'] += '; const workspace = {element:<WorkbenchPage/>}'
  assert.deepEqual(checkPageLayouts(input), [])
  delete input.registry.exceptions.workbench.reason
  assert.ok(codes(input).includes('schema'))
})

test('does not accept pending entries or a registry declaration without its frame', () => {
  const input = fixture()
  input.registry.pages.projects.status = 'pending'
  input.files['src/routes/projects.tsx'] = 'export default function ProjectsPage() { return <main/> }'
  assert.ok(codes(input).includes('pending-page'))
  assert.ok(codes(input).includes('missing-frame'))
})

test('reports a missing source and unknown recipe', () => {
  const input = fixture()
  delete input.files['src/routes/projects.tsx']
  input.registry.pages.projects.recipe = 'unowned'
  assert.ok(codes(input).includes('missing-source'))
  assert.ok(codes(input).includes('unknown-recipe'))
})

test('pre-build manifest parity accepts Git line endings but rejects CSS changes', () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'pdo-layout-parity-'))
  try {
    const script = path.join(temp, 'scripts/visual-manifest/verify-parity.mjs')
    const tokens = path.join(temp, 'src/styles/tokens.css')
    const manifest = path.join(temp, 'src/config/visual.manifest.json')
    for (const file of [script, tokens, manifest]) fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.copyFileSync(fileURLToPath(new URL('../../apps/web/scripts/visual-manifest/verify-parity.mjs', import.meta.url)), script)
    const header = '/* Generated */\n'
    const content = ':root {\n  --page-width: 1200px;\n}\n'
    fs.writeFileSync(manifest, JSON.stringify({ css: { header, sections: [{ content }] } }))
    for (const newline of ['\n', '\r\n']) {
      fs.writeFileSync(tokens, (header + content).replace(/\n/g, newline))
      const result = spawnSync(process.execPath, [script], { encoding: 'utf8' })
      assert.equal(result.status, 0, result.stderr)
      assert.match(result.stdout, /PARITY OK/)
    }
    fs.writeFileSync(tokens, (header + content).replace('1200px', '1100px'))
    const changed = spawnSync(process.execPath, [script], { encoding: 'utf8' })
    assert.equal(changed.status, 1)
    assert.match(changed.stderr, /PARITY FAILED/)
  } finally {
    assert.equal(path.dirname(path.resolve(temp)), path.resolve(os.tmpdir()))
    assert.ok(path.basename(temp).startsWith('pdo-layout-parity-'))
    fs.rmSync(temp, { recursive: true, force: true })
  }
})
