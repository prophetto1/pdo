#!/usr/bin/env node
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'
import Ajv from 'ajv'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const web = path.join(root, 'apps/web')
const ts = createRequire(path.join(web, 'package.json'))('typescript')

const parse = (name, text) => ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const walk = (node, visit) => { visit(node); ts.forEachChild(node, (child) => walk(child, visit)) }
const propertyName = (node) => ts.isIdentifier(node) || ts.isStringLiteral(node) ? node.text : ''
const jsxName = (node, source) => ts.isJsxSelfClosingElement(node)
  ? node.tagName.getText(source)
  : ts.isJsxElement(node) ? node.openingElement.tagName.getText(source) : null
const literal = (attribute) => {
  const value = attribute?.initializer
  if (value && ts.isStringLiteral(value)) return value.text
  if (value && ts.isJsxExpression(value) && value.expression && ts.isStringLiteral(value.expression)) return value.expression.text
  return null
}

function overridesFrameGeometry(className) {
  // Variant colons outside brackets delimit utilities; arbitrary properties
  // contain their own colon. Tailwind supports both !utility and utility!.
  let depth = 0
  let start = 0
  for (let i = 0; i < className.length; i += 1) {
    if (className[i] === '[' || className[i] === '(') depth += 1
    else if (className[i] === ']' || className[i] === ')') depth -= 1
    else if (className[i] === ':' && depth === 0) start = i + 1
  }
  const utility = className.slice(start).replace(/^!/, '').replace(/!$/, '').replace(/^-/, '')
  const property = utility.match(/^\[([^:]+):/)?.[1]
  if (property) {
    return /^(?:all|display|(?:min-|max-)?(?:width|inline-size)|padding(?:-.+)?|margin(?:-.+)?|(?:row-|column-)?gap|grid(?:-.+)?|flex(?:-.+)?|--page-.+|--shell-(?:settings|table)-content-max)$/.test(property)
  }
  return /^(?:(?:max-w|min-w|w|size|p[xytrblse]?|m[xytrblse]?|gap(?:-[xy])?|space-[xy])-|(?:grid|flex)(?:-|$)|(?:inline-grid|inline-flex|block|inline-block|inline|contents|hidden)$)/.test(utility)
}

/** Pure validation entry point: fixtures exercise the actual checker, not a copy. */
export function checkPageLayouts({ registry, schema, manifest, files }) {
  const errors = []
  const report = (code, detail) => errors.push({ code, detail })
  const validate = new Ajv({ allErrors: true, strict: true }).compile(schema)
  if (!validate(registry)) {
    report('schema', new Ajv().errorsText(validate.errors))
    return errors
  }
  const declarations = new Map()
  for (const [id, entry] of Object.entries({ ...registry.pages, ...registry.exceptions })) {
    for (const source of [entry.source, entry.routeSource].filter(Boolean)) {
      if (!Object.hasOwn(files, source)) report('missing-source', `${id}: ${source}`)
    }
    for (const component of entry.components) {
      if (declarations.has(component)) report('duplicate-owner', component)
      declarations.set(component, { id, source: entry.routeSource ?? entry.source })
    }
    if (Object.hasOwn(registry.pages, id)) {
      if (!Object.hasOwn(registry.recipes, entry.recipe)) report('unknown-recipe', `${id}: ${entry.recipe}`)
      if (entry.status !== 'ready') report('pending-page', id)
    }
  }

  const main = parse('src/main.tsx', files['src/main.tsx'] ?? '')
  const imports = new Map()
  for (const node of main.statements) {
    if (!ts.isImportDeclaration(node) || !node.importClause || !ts.isStringLiteral(node.moduleSpecifier)) continue
    const specifier = node.moduleSpecifier.text
    const base = specifier.startsWith('@/') ? `src/${specifier.slice(2)}`
      : specifier.startsWith('./') ? `src/${specifier.slice(2)}` : null
    if (!base) continue
    const owner = ['.tsx', '.ts', '/index.tsx'].map((suffix) => base + suffix).find((candidate) => Object.hasOwn(files, candidate))
    const names = [node.importClause.name?.text]
    const bindings = node.importClause.namedBindings
    if (bindings && ts.isNamedImports(bindings)) names.push(...bindings.elements.map((item) => item.name.text))
    for (const name of names.filter(Boolean)) imports.set(name, owner ?? base)
  }
  let mounts = 0
  walk(main, (node) => {
    if (!ts.isPropertyAssignment(node)) return
    const key = propertyName(node.name)
    if (!['element', 'errorElement', 'Component', 'ErrorBoundary'].includes(key)) return
    const component = ['Component', 'ErrorBoundary'].includes(key) && ts.isIdentifier(node.initializer)
      ? node.initializer.text : jsxName(node.initializer, main)
    if (!component) {
      report('unresolved-route', `${key}: ${node.initializer.getText(main)}`)
      return
    }
    mounts += 1
    const declared = declarations.get(component)
    if (!declared) report('unregistered-route', component)
    else if (imports.has(component) && imports.get(component) !== declared.source) {
      report('route-owner-drift', `${component}: imports ${imports.get(component)}, registry says ${declared.source}`)
    }
  })
  if (mounts === 0) report('missing-router', 'No route mounts found in src/main.tsx')

  const framed = new Set()
  for (const [sourcePath, text] of Object.entries(files)) {
    if (!sourcePath.endsWith('.tsx')) continue
    const source = parse(sourcePath, text)
    walk(source, (node) => {
      if (!ts.isJsxOpeningElement(node) && !ts.isJsxSelfClosingElement(node)) return
      if (node.tagName.getText(source) !== 'PageFrame') return
      const attrs = node.attributes.properties
      const attr = (name) => attrs.find((item) => ts.isJsxAttribute(item) && item.name.getText(source) === name)
      const id = literal(attr('pageId'))
      if (!id || !Object.hasOwn(registry.pages, id)) report('unknown-page', `${sourcePath}: ${id ?? 'nonliteral pageId'}`)
      else if (registry.pages[id].source !== sourcePath) report('frame-owner-drift', `${id}: mounted in ${sourcePath}`)
      else framed.add(id)
      if (attrs.some(ts.isJsxSpreadAttribute) || attr('style')) report('frame-override', `${sourcePath}: style/spread can override governed geometry`)
      const classAttr = attr('className')
      const classes = literal(classAttr)
      if (classAttr && classes === null) report('frame-override', `${sourcePath}: dynamic frame className`)
      if (classes?.split(/\s+/).some(overridesFrameGeometry)) {
        report('frame-override', `${sourcePath}: frame cap, gutters and display belong to PageLayout`)
      }
    })
  }
  for (const id of Object.keys(registry.pages)) {
    if (!framed.has(id)) report('missing-frame', `${id}: registered owner does not mount its PageFrame`)
  }

  const authoredCss = [
    ...(manifest.css?.sections ?? []).map((section) => section.content),
    ...Object.entries(files).filter(([name]) => name.endsWith('.css') && name !== 'src/styles/tokens.css').map(([, css]) => css),
  ].join('\n').replace(/\/\*[\s\S]*?\*\//g, '')
  for (const token of new Set(Object.values(registry.recipes).map((recipe) => recipe.maxWidthToken))) {
    const escaped = token.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const count = [...authoredCss.matchAll(new RegExp(`${escaped}\\s*:`, 'g'))].length
    if (count === 0) report('unknown-token', token)
    if (count > 1) report('duplicate-token', `${token}: ${count} authored definitions`)
  }
  if (/\[data-slot\s*=\s*["']?scroll-area-viewport["']?\]\s*>\s*(?:div\b|\*)/.test(authoredCss)) {
    report('broad-scroll-selector', 'Scope scroll safety to the owned scroll-area-content slot, not page children')
  }
  return errors
}

function readSources(directory, prefix = 'src') {
  const files = {}
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const filename = path.join(directory, entry.name)
    const key = `${prefix}/${entry.name}`
    if (entry.isDirectory()) Object.assign(files, readSources(filename, key))
    else if (/\.(tsx?|css)$/.test(entry.name)) files[key] = fs.readFileSync(filename, 'utf8')
  }
  return files
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const read = (name) => JSON.parse(fs.readFileSync(path.join(web, name), 'utf8'))
  const registry = read('src/config/page-layouts.json')
  const errors = checkPageLayouts({
    registry, schema: read('src/config/page-layouts.schema.json'),
    manifest: read('src/config/visual.manifest.json'), files: readSources(path.join(web, 'src')),
  })
  for (const error of errors) console.error(`[layout:${error.code}] ${error.detail}`)
  if (errors.length) process.exitCode = 1
  else console.log(`PAGE LAYOUT OK — ${Object.keys(registry.pages).length} frames; ${Object.keys(registry.exceptions).length} documented exceptions; route ownership and page tokens verified`)
}
