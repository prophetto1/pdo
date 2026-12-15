import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { fileURLToPath } from "node:url"
import path from "node:path"
import {Ajv2020} from "ajv/dist/2020.js"

import {
  CatalogTargetRefSchema,
  PROVIDER_CATALOG_SCHEMA_VERSION,
  canonicalSchemaText,
  catalogSchemaHash,
  parseLlmCatalog,
  parseLlmRuntimeManifest,
  parseVoiceRuntimeManifest,
  parseVoiceServices,
} from "../src/index.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const fixtureRoot = path.join(packageRoot, "test", "fixtures")

function fixture(name: string): Record<string, unknown> {
  return JSON.parse(readFileSync(path.join(fixtureRoot, name), "utf8")) as Record<string, unknown>
}

test("all four versioned fixture artifacts validate against the committed schema hash", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const artifacts = [
    ["llm-catalog.v1.json", parseLlmCatalog],
    ["llm-runtime.v1.json", parseLlmRuntimeManifest],
    ["voice-services.v1.json", parseVoiceServices],
    ["voice-runtime.v1.json", parseVoiceRuntimeManifest],
  ] as const

  for (const [name, parse] of artifacts) {
    const value = fixture(name)
    assert.equal(value.schema_version, PROVIDER_CATALOG_SCHEMA_VERSION)
    assert.equal(value.schema_hash, schemaHash)
    assert.doesNotThrow(() => parse(value, schemaHash), name)
  }
})

test("the committed JSON Schema is deterministic and independently validates artifact shape", () => {
  const schemaPath = path.join(
    packageRoot,
    "generated",
    "contracts",
    "provider-catalog.v1.schema.json",
  )
  const committed = readFileSync(schemaPath, "utf8").replace(/\r\n/gu, "\n")
  assert.equal(committed, canonicalSchemaText())

  const ajv = new Ajv2020({allErrors: true, strict: true})
  const validate = ajv.compile(JSON.parse(committed))
  for (const name of [
    "llm-catalog.v1.json",
    "llm-runtime.v1.json",
    "voice-services.v1.json",
    "voice-runtime.v1.json",
  ]) {
    assert.equal(validate(fixture(name)), true, `${name}: ${JSON.stringify(validate.errors)}`)
  }

  const invalid = fixture("voice-runtime.v1.json")
  ;(invalid.adapters as Array<Record<string, unknown>>)[0]!.endpoint = "https://example.invalid"
  assert.equal(validate(invalid), false)
})

test("catalog target references are capability-discriminated", () => {
  assert.equal(
    CatalogTargetRefSchema.parse({capability: "llm", provider_id: "openai", model_id: "gpt-5"}).capability,
    "llm",
  )
  assert.equal(
    CatalogTargetRefSchema.parse({
      capability: "stt",
      provider_id: "soniox",
      service_id: "soniox.streaming-stt",
      model_id: "stt-rt-v5",
    }).capability,
    "stt",
  )
  assert.equal(
    CatalogTargetRefSchema.parse({
      capability: "tts",
      provider_id: "soniox",
      service_id: "soniox.streaming-tts",
      model_id: "soniox-tts-v1",
      voice_id: "soniox.default",
    }).capability,
    "tts",
  )
  assert.throws(() => CatalogTargetRefSchema.parse({capability: "tts", provider_id: "soniox", model_id: "x"}))
})

test("stable identifiers reject uppercase, whitespace, traversal, and empty values", () => {
  const value = fixture("llm-catalog.v1.json")
  const schemaHash = catalogSchemaHash(packageRoot)
  for (const providerId of ["OpenAI", "open ai", "../openai", ""]) {
    const candidate = structuredClone(value)
    ;(candidate.providers as Array<Record<string, unknown>>)[0]!.provider_id = providerId
    assert.throws(() => parseLlmCatalog(candidate, schemaHash), providerId)
  }
})

test("upstream model identifiers may retain slash-delimited provider identity", () => {
  const value = fixture("llm-catalog.v1.json")
  const schemaHash = catalogSchemaHash(packageRoot)
  ;(value.llm_models as Array<Record<string, unknown>>)[0]!.model_id = "meta/llama-4-maverick"
  assert.doesNotThrow(() => parseLlmCatalog(value, schemaHash))
})

test("unknown fields and forbidden runtime authority fields fail closed", () => {
  const value = fixture("voice-runtime.v1.json")
  const schemaHash = catalogSchemaHash(packageRoot)
  const adapter = (value.adapters as Array<Record<string, unknown>>)[0]!
  adapter.endpoint = "https://example.invalid"
  adapter.executable = "python"
  assert.throws(() => parseVoiceRuntimeManifest(value, schemaHash), /forbidden|unrecognized/i)
})

test("duplicate stable identities are rejected", () => {
  const value = fixture("llm-catalog.v1.json")
  const schemaHash = catalogSchemaHash(packageRoot)
  const providers = value.providers as Array<Record<string, unknown>>
  providers.push(structuredClone(providers[0]!))
  assert.throws(() => parseLlmCatalog(value, schemaHash), /duplicate/i)
})

test("schema version and schema hash mismatches are rejected", () => {
  const value = fixture("llm-catalog.v1.json")
  const schemaHash = catalogSchemaHash(packageRoot)
  value.schema_version = "pdo.provider-catalog.v2"
  assert.throws(() => parseLlmCatalog(value, schemaHash), /schema_version/i)
  value.schema_version = PROVIDER_CATALOG_SCHEMA_VERSION
  value.schema_hash = "f".repeat(64)
  assert.throws(() => parseLlmCatalog(value, schemaHash), /schema_hash/i)
})
