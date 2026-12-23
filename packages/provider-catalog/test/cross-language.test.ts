import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { spawnSync } from "node:child_process"
import test from "node:test"
import { fileURLToPath } from "node:url"
import path from "node:path"

import {catalogSchemaHash, parseCatalogArtifact} from "../src/index.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const repoRoot = path.resolve(packageRoot, "../..")
const fixtureRoot = path.join(packageRoot, "test", "fixtures")

function fixture(name: string): Record<string, unknown> {
  return JSON.parse(readFileSync(path.join(fixtureRoot, name), "utf8")) as Record<string, unknown>
}

function pythonAccepts(values: readonly unknown[], schemaHash: string): boolean[] {
  const script = [
    "import importlib.util, json, pathlib, sys",
    "module_path = pathlib.Path('app/schemas/provider_catalog.py').resolve()",
    "spec = importlib.util.spec_from_file_location('pdo_provider_catalog_contract', module_path)",
    "module = importlib.util.module_from_spec(spec)",
    "sys.modules[spec.name] = module",
    "spec.loader.exec_module(module)",
    "results = []",
    "for payload in json.load(sys.stdin):",
    "    try:",
    "        module.validate_catalog_artifact(payload, sys.argv[1])",
    "        results.append(True)",
    "    except Exception:",
    "        results.append(False)",
    "print(json.dumps(results))",
  ].join("\n")
  const result = spawnSync("uv", ["run", "python", "-c", script, schemaHash], {
    cwd: path.join(repoRoot, "services", "api"),
    input: JSON.stringify(values),
    encoding: "utf8",
    windowsHide: true,
  })
  assert.equal(result.status, 0, result.stderr)
  return JSON.parse(result.stdout) as boolean[]
}

test("TypeScript and Python accept the same four valid artifacts", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const names = [
    "llm-catalog.v1.json",
    "llm-runtime.v1.json",
  ]
  const values = names.map(fixture)
  const pythonResults = pythonAccepts(values, schemaHash)
  for (const [index, name] of names.entries()) {
    const value = values[index]!
    assert.doesNotThrow(() => parseCatalogArtifact(value, schemaHash), `TypeScript: ${name}`)
    assert.equal(pythonResults[index], true, `Python: ${name}`)
  }
})

test("TypeScript and Python reject the same unknown-field, duplicate-id, and hash cases", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const cases: Array<Record<string, unknown>> = []

  const unknown = fixture("llm-runtime.v1.json")
  ;(unknown.adapters as Array<Record<string, unknown>>)[0]!.package = "unreviewed-package"
  cases.push(unknown)

  const duplicate = fixture("llm-catalog.v1.json")
  const models = duplicate.llm_models as Array<Record<string, unknown>>
  models.push(structuredClone(models[0]!))
  cases.push(duplicate)

  const hashMismatch = fixture("llm-catalog.v1.json")
  hashMismatch.schema_hash = "a".repeat(64)
  cases.push(hashMismatch)

  const unsafeDocumentationUrl = fixture("llm-catalog.v1.json")
  ;(unsafeDocumentationUrl.providers as Array<Record<string, unknown>>)[0]!.documentation_url = "javascript:alert(1)"
  cases.push(unsafeDocumentationUrl)

  const credentialBearingDocumentationUrl = fixture("llm-catalog.v1.json")
  ;(credentialBearingDocumentationUrl.providers as Array<Record<string, unknown>>)[0]!.documentation_url =
    "https://operator:secret@example.test/docs"
  cases.push(credentialBearingDocumentationUrl)

  const impossibleReleaseDate = fixture("llm-catalog.v1.json")
  ;(impossibleReleaseDate.llm_models as Array<Record<string, unknown>>)[0]!.release_date = "2026-02-30"
  cases.push(impossibleReleaseDate)

  const explicitNullOptionalField = fixture("llm-catalog.v1.json")
  ;(explicitNullOptionalField.providers as Array<Record<string, unknown>>)[0]!.documentation_url = null
  cases.push(explicitNullOptionalField)

  const emptyRuntimeManifest = fixture("llm-runtime.v1.json")
  emptyRuntimeManifest.adapters = []
  cases.push(emptyRuntimeManifest)

  const selectWithoutAllowedValues = fixture("llm-catalog.v1.json")
  const selectField = (selectWithoutAllowedValues.credential_schemas as Array<Record<string, unknown>>)[0]!
    .fields as Array<Record<string, unknown>>
  selectField[0]!.input_kind = "select"
  cases.push(selectWithoutAllowedValues)

  const orphanedCredentialSchema = fixture("llm-catalog.v1.json")
  ;(orphanedCredentialSchema.credential_schemas as Array<Record<string, unknown>>).push({
    schema_id: "orphan.api-key.v1",
    version: 1,
    fields: [{
      field_id: "api_key",
      input_kind: "secret",
      required: true,
      label: "API key",
      help: "This schema is intentionally unreferenced.",
    }],
    provenance: {source: "pdo-test", revision: "test-fixture"},
  })
  cases.push(orphanedCredentialSchema)

  const pythonResults = pythonAccepts(cases, schemaHash)
  for (const [index, value] of cases.entries()) {
    assert.throws(() => parseCatalogArtifact(value, schemaHash))
    assert.equal(pythonResults[index], false)
  }
})
