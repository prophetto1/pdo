#!/usr/bin/env node
import {existsSync, lstatSync, readFileSync, readdirSync, realpathSync, statSync, writeFileSync} from "node:fs"
import path from "node:path"
import {fileURLToPath} from "node:url"

import {
  MODELS_DEV_PINNED_COMMIT,
  canonicalSchemaText,
  catalogSchemaHash,
  generateModelsDevCatalog,
  loadModelsDevSource,
  modelsDevProvenance,
  stableJsonText,
} from "../packages/provider-catalog/dist/src/index.js"

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")
const packageRoot = path.join(repoRoot, "packages", "provider-catalog")
const custodyRoot = path.join(repoRoot, "third_party", "models-dev")
const repoRealRoot = realpathSync.native(repoRoot)
const comparablePath = (value) => process.platform === "win32"
  ? path.resolve(value).toLowerCase()
  : path.resolve(value)
if (comparablePath(repoRealRoot) !== comparablePath(repoRoot)) {
  throw new Error(`repository root is redirected through a filesystem link: ${repoRoot}`)
}
const verifiedDirectories = new Set([comparablePath(repoRoot)])

function isContained(root, candidate) {
  const relative = path.relative(root, candidate)
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative))
}

function verifyDirectory(directory) {
  const resolved = path.resolve(directory)
  if (!isContained(repoRoot, resolved)) throw new Error(`catalog path escapes repository: ${resolved}`)
  const identity = comparablePath(resolved)
  if (verifiedDirectories.has(identity)) return
  verifyDirectory(path.dirname(resolved))
  const stat = lstatSync(resolved)
  if (!stat.isDirectory() || stat.isSymbolicLink()) {
    throw new Error(`catalog directory is a link or non-directory: ${resolved}`)
  }
  const real = realpathSync.native(resolved)
  if (!isContained(repoRealRoot, real) || comparablePath(real) !== identity) {
    throw new Error(`catalog directory is redirected: ${resolved}`)
  }
  verifiedDirectories.add(identity)
}

function verifyFileBoundary(filePath, mayBeMissing = false) {
  const resolved = path.resolve(filePath)
  if (!isContained(repoRoot, resolved)) throw new Error(`catalog file escapes repository: ${resolved}`)
  verifyDirectory(path.dirname(resolved))
  if (mayBeMissing && !existsSync(resolved)) return
  const stat = lstatSync(resolved)
  if (!stat.isFile() || stat.isSymbolicLink()) {
    throw new Error(`catalog file is a link or non-regular file: ${resolved}`)
  }
}

function parseArguments(argv) {
  let write = false
  let importedAt = ""
  for (let index = 0; index < argv.length; index += 1) {
    const value = argv[index]
    if (value === "--write") {
      write = true
      continue
    }
    if (value === "--imported-at") {
      importedAt = argv[index + 1] ?? ""
      index += 1
      continue
    }
    throw new Error(`unknown argument: ${value}`)
  }
  if (write && !importedAt) throw new Error("--write requires --imported-at with an explicit audit timestamp")
  if (!write && importedAt) throw new Error("--imported-at is valid only with --write")
  return {write, importedAt}
}

function normalizedText(filePath) {
  verifyFileBoundary(filePath)
  return readFileSync(filePath, "utf8").replace(/\r\n/gu, "\n")
}

function writeGenerated(filePath, text) {
  const parent = path.dirname(filePath)
  verifyDirectory(parent)
  verifyFileBoundary(filePath, true)
  writeFileSync(filePath, text, "utf8")
}

function assertExact(filePath, expected) {
  if (!existsSync(filePath)) throw new Error(`generated artifact is missing: ${path.relative(repoRoot, filePath)}`)
  const actual = normalizedText(filePath)
  if (actual !== expected) throw new Error(`generated artifact drift: ${path.relative(repoRoot, filePath)}`)
}

function listBlobFiles(root) {
  const output = []
  const visit = (directory) => {
    verifyDirectory(directory)
    for (const entry of readdirSync(directory, {withFileTypes: true})) {
      const absolute = path.join(directory, entry.name)
      const stat = lstatSync(absolute)
      if (stat.isSymbolicLink()) {
        throw new Error(`linked custody entry: ${path.relative(repoRoot, absolute)}`)
      }
      if (stat.isDirectory()) visit(absolute)
      else if (stat.isFile()) {
        verifyFileBoundary(absolute)
        output.push(path.relative(root, absolute).replaceAll("\\", "/"))
      } else {
        throw new Error(`non-regular custody entry: ${path.relative(repoRoot, absolute)}`)
      }
    }
  }
  visit(root)
  return output.sort()
}

function assertBlobSet() {
  const source = loadModelsDevSource(custodyRoot)
  const expected = [...new Set(source.records.map((record) => `${record.sha256.slice(0, 2)}/${record.sha256}`))].sort()
  const blobRoot = path.join(custodyRoot, "source", "blobs", "sha256")
  const actual = listBlobFiles(blobRoot)
  if (JSON.stringify(actual) !== JSON.stringify(expected)) {
    throw new Error(`Models.dev custody blob set drift: expected ${expected.length}, found ${actual.length}`)
  }
}

function main() {
  const options = parseArguments(process.argv.slice(2))
  const schemaPath = path.join(packageRoot, "generated", "contracts", "provider-catalog.v1.schema.json")
  assertExact(schemaPath, canonicalSchemaText())
  const schemaHash = catalogSchemaHash(packageRoot)
  const generated = generateModelsDevCatalog({
    custodyRoot,
    schemaHash,
    donorCommit: MODELS_DEV_PINNED_COMMIT,
  })
  const catalogPath = path.join(packageRoot, "generated", "llm-catalog.v1.json")
  const manifestPath = path.join(packageRoot, "generated", "manifest.json")
  const provenancePath = path.join(custodyRoot, "PROVENANCE.json")

  if (options.write) {
    writeGenerated(catalogPath, generated.catalogText)
    writeGenerated(manifestPath, generated.manifestText)
    writeGenerated(
      provenancePath,
      stableJsonText(modelsDevProvenance(generated, options.importedAt)),
    )
  } else {
    assertExact(catalogPath, generated.catalogText)
    assertExact(manifestPath, generated.manifestText)
    if (!existsSync(provenancePath) || !statSync(provenancePath).isFile()) {
      throw new Error("Models.dev provenance artifact is missing")
    }
    const provenance = JSON.parse(normalizedText(provenancePath))
    const importedAt = String(provenance.imported_at ?? "")
    assertExact(provenancePath, stableJsonText(modelsDevProvenance(generated, importedAt)))
  }

  assertBlobSet()
  process.stdout.write(
    `${JSON.stringify({
      status: options.write ? "written" : "verified",
      schema_hash: schemaHash,
      catalog_sha256: generated.manifest.catalog_sha256,
      catalog_revision: generated.manifest.catalog_revision,
      counts: generated.manifest.counts,
    })}\n`,
  )
}

main()
