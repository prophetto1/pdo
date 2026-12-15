import assert from "node:assert/strict"
import path from "node:path"
import test from "node:test"
import {fileURLToPath} from "node:url"

import {catalogSchemaHash} from "../src/index.js"
import {generateModelsDevCatalog, modelsDevProvenance} from "../src/modelsdev-generate.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const repoRoot = path.resolve(packageRoot, "../..")

test("Models.dev generation is byte-deterministic and wall-clock free", () => {
  const options = {
    custodyRoot: path.join(repoRoot, "third_party", "models-dev"),
    schemaHash: catalogSchemaHash(packageRoot),
    donorCommit: "78bdefe1cf8776427a1c6702116c3139bc700ebb",
  }
  const first = generateModelsDevCatalog(options)
  const second = generateModelsDevCatalog(options)
  assert.equal(first.catalogText, second.catalogText)
  assert.equal(first.manifestText, second.manifestText)
  assert.match(first.manifest.catalog_sha256, /^[a-f0-9]{64}$/u)
  assert.equal("generated_at" in first.manifest, false)
  assert.equal("imported_at" in first.manifest, false)
})

test("Models.dev provenance requires an explicit canonical UTC audit timestamp", () => {
  const generated = generateModelsDevCatalog({
    custodyRoot: path.join(repoRoot, "third_party", "models-dev"),
    schemaHash: catalogSchemaHash(packageRoot),
    donorCommit: "78bdefe1cf8776427a1c6702116c3139bc700ebb",
  })
  assert.equal(
    modelsDevProvenance(generated, "2026-08-13T19:45:02Z").imported_at,
    "2026-08-13T19:45:02Z",
  )
  for (const value of [
    "2026-08-13T19:45:02.000Z",
    "2026-08-13T12:45:02-07:00",
    "2026-02-30T19:45:02Z",
  ]) {
    assert.throws(() => modelsDevProvenance(generated, value), /timestamp/i)
  }
})
