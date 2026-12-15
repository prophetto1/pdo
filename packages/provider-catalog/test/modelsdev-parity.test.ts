import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import path from "node:path"
import test from "node:test"
import {fileURLToPath} from "node:url"

import {catalogSchemaHash, parseLlmCatalog} from "../src/index.js"
import {generateModelsDevCatalog} from "../src/modelsdev-generate.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const repoRoot = path.resolve(packageRoot, "../..")
const custodyRoot = path.join(repoRoot, "third_party", "models-dev")

test("generated Models.dev catalog preserves pinned counts and selected OpenAI facts", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const generated = generateModelsDevCatalog({
    custodyRoot,
    schemaHash,
    donorCommit: "78bdefe1cf8776427a1c6702116c3139bc700ebb",
  })
  const catalog = parseLlmCatalog(generated.catalog, schemaHash)
  assert.equal(catalog.providers.length, 204)
  assert.equal(generated.manifest.counts.provider_model_sources, 7467)
  assert.equal(catalog.llm_models.length, generated.manifest.counts.provider_models)
  assert.equal(generated.manifest.counts.lab_model_sources, 362)
  assert.equal(generated.manifest.counts.lab_models, 362)
  assert.equal(generated.manifest.counts.symlinks, 176)
  assert.equal(generated.manifest.counts.paths, 8033)
  assert.equal(generated.manifest.counts.windows_incompatible_paths, 212)
  assert.equal(
    generated.manifest.omitted_provider_models.filter((model) => model.reason === "missing_logical_target").length,
    32,
  )

  const openai = catalog.providers.find((provider) => provider.provider_id === "openai")
  assert.deepEqual(openai?.declared_environment_names, ["OPENAI_API_KEY"])
  assert.deepEqual(openai?.connection_kinds, ["api_key", "subscription_runtime"])

  const gpt5 = catalog.llm_models.find(
    (model) => model.provider_id === "openai" && model.model_id === "gpt-5",
  )
  assert.equal(gpt5?.display_name, "GPT-5")
  assert.equal(gpt5?.limits.context_tokens, 400000)
  assert.equal(gpt5?.costs?.input_per_million, 1.25)
  assert.equal(gpt5?.costs?.cache_read_per_million, 0.125)
  assert.equal(gpt5?.variants.length, 4)
  assert.deepEqual(gpt5?.variants.find((variant) => variant.variant_id === "low"), {
    variant_id: "low",
    label: "Low reasoning",
    kind: "reasoning_effort",
    effort: "low",
  })
  assert.equal("streaming" in (gpt5?.capabilities ?? {}), false)

  const boundedBudget = catalog.llm_models.find(
    (model) => model.provider_id === "302ai" && model.model_id === "claude-haiku-4-5",
  )
  assert.deepEqual(boundedBudget?.variants.find((variant) => variant.variant_id === "budget"), {
    variant_id: "budget",
    label: "Reasoning token budget",
    kind: "reasoning_budget",
    minimum_tokens: 1024,
    maximum_tokens: 63999,
  })
})

test("committed generated catalog and manifest equal the custody-derived output", () => {
  const schemaHash = catalogSchemaHash(packageRoot)
  const generated = generateModelsDevCatalog({
    custodyRoot,
    schemaHash,
    donorCommit: "78bdefe1cf8776427a1c6702116c3139bc700ebb",
  })
  assert.equal(
    readFileSync(path.join(packageRoot, "generated", "llm-catalog.v1.json"), "utf8").replace(/\r\n/gu, "\n"),
    generated.catalogText,
  )
  assert.equal(
    readFileSync(path.join(packageRoot, "generated", "manifest.json"), "utf8").replace(/\r\n/gu, "\n"),
    generated.manifestText,
  )
})
