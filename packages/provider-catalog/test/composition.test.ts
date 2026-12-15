import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { fileURLToPath } from "node:url"
import path from "node:path"

import {catalogSchemaHash, composeProviderCatalog} from "../src/index.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const fixtureRoot = path.join(packageRoot, "test", "fixtures")
const load = (name: string): Record<string, unknown> =>
  JSON.parse(readFileSync(path.join(fixtureRoot, name), "utf8")) as Record<string, unknown>

function fourArtifacts() {
  return {
    llmCatalog: load("llm-catalog.v1.json"),
    llmRuntime: load("llm-runtime.v1.json"),
    voiceServices: load("voice-services.v1.json"),
    voiceRuntime: load("voice-runtime.v1.json"),
  }
}

test("composition accepts exactly the four named artifact positions", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const result = composeProviderCatalog(fourArtifacts(), schemaHash)
  assert.equal(result.providers.length, 2)
  assert.equal(result.llm_models.length, 2)
  assert.equal(result.stt_models.length, 1)
  assert.equal(result.tts_services.length, 1)
  assert.equal(result.tts_voices.length, 1)
  assert.equal(result.adapters.length, 4)
  assert.deepEqual(
    result.adapters
      .filter((adapter) => adapter.capability === "llm" && adapter.model_ids.includes("gpt-5.4"))
      .map((adapter) => adapter.adapter_id),
    ["openai.codex-subscription", "opencode.http.openai"],
  )
  assert.throws(() =>
    composeProviderCatalog({...fourArtifacts(), discovery_path: "runtime-scan"} as never, schemaHash),
  )
})

test("speech artifacts may be explicitly absent without becoming packaged", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const artifacts = fourArtifacts()
  const result = composeProviderCatalog(
    {...artifacts, voiceServices: null, voiceRuntime: null},
    schemaHash,
  )
  assert.equal(result.component_revisions.speech_catalog_revision, null)
  assert.equal(result.component_revisions.speech_runtime_revision, null)
  assert.deepEqual(result.stt_models, [])
  assert.deepEqual(result.tts_services, [])
  assert.deepEqual(result.tts_voices, [])
  assert.equal(result.adapters.length, 2)
})

test("composition revision is deterministic and content-bound", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const first = composeProviderCatalog(fourArtifacts(), schemaHash)
  const second = composeProviderCatalog(fourArtifacts(), schemaHash)
  assert.equal(first.composition_revision, second.composition_revision)

  const changed = fourArtifacts()
  ;((changed.llmCatalog.llm_models as Array<Record<string, unknown>>)[0]!.limits as Record<string, unknown>).output_tokens = 64000
  const third = composeProviderCatalog(changed, schemaHash)
  assert.notEqual(first.composition_revision, third.composition_revision)
})

test("provider identity conflicts and descriptor-to-adapter mismatches fail", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const identityConflict = fourArtifacts()
  ;(identityConflict.voiceServices.providers as Array<Record<string, unknown>>).push({
    ...(identityConflict.llmCatalog.providers as Array<Record<string, unknown>>)[0],
    display_name: "Different OpenAI",
  })
  ;(identityConflict.voiceServices.credential_schemas as Array<Record<string, unknown>>).push(
    structuredClone(
      (identityConflict.llmCatalog.credential_schemas as Array<Record<string, unknown>>)[0]!,
    ),
  )
  assert.throws(() => composeProviderCatalog(identityConflict, schemaHash), /provider identity conflict/i)

  const missingModel = fourArtifacts()
  ;(missingModel.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!.model_ids = ["not-cataloged"]
  assert.throws(() => composeProviderCatalog(missingModel, schemaHash), /not cataloged/i)
})

test("adapter references remain provider-scoped and adapter ids are globally unique", () => {
  const schemaHash = catalogSchemaHash(packageRoot)

  const crossProviderModel = fourArtifacts()
  ;(crossProviderModel.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!.provider_ids = ["soniox"]
  assert.throws(() => composeProviderCatalog(crossProviderModel, schemaHash), /provider-scoped|compatible/i)

  const ambiguousCrossProduct = fourArtifacts()
  const ambiguousAdapter = (ambiguousCrossProduct.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!
  ambiguousAdapter.provider_ids = ["openai", "soniox"]
  ambiguousAdapter.connection_kinds = ["api_key"]
  ambiguousAdapter.auth_method_ids = ["openai.api-key", "soniox.api-key"]
  assert.throws(() => composeProviderCatalog(ambiguousCrossProduct, schemaHash), /soniox\/gpt-5/i)

  const incompatibleConnectionKind = fourArtifacts()
  ;(incompatibleConnectionKind.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!.connection_kinds = ["gateway"]
  assert.throws(() => composeProviderCatalog(incompatibleConnectionKind, schemaHash), /connection kind/i)

  const unknownAuthMethod = fourArtifacts()
  ;(unknownAuthMethod.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!.auth_method_ids = [
    "openai.not-cataloged",
  ]
  assert.throws(() => composeProviderCatalog(unknownAuthMethod, schemaHash), /auth method/i)

  const mixedProfileAuthority = fourArtifacts()
  const mixed = (mixedProfileAuthority.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!
  mixed.connection_kinds = ["api_key", "subscription_runtime"]
  mixed.auth_method_ids = ["openai.api-key", "openai.codex-subscription"]
  mixed.runtime_profile_ids = ["openai.codex-v1"]
  assert.throws(() => composeProviderCatalog(mixedProfileAuthority, schemaHash), /mix|authority/i)

  const duplicateAdapter = fourArtifacts()
  const llmAdapterId = (duplicateAdapter.llmRuntime.adapters as Array<Record<string, unknown>>)[0]!.adapter_id
  ;(duplicateAdapter.voiceRuntime.adapters as Array<Record<string, unknown>>)[0]!.adapter_id = llmAdapterId
  assert.throws(() => composeProviderCatalog(duplicateAdapter, schemaHash), /duplicate adapter id/i)
})
