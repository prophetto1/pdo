import assert from "node:assert/strict"
import { test } from "node:test"

import { Effect } from "effect"

import * as LLM from "../src/adopted/opencode/llm/llm"
import * as Providers from "../src/adopted/opencode/llm/providers"
import * as OpenAI from "../src/adopted/opencode/llm/providers/openai"
import { LLMClient } from "../src/adopted/opencode/llm/route/client"
import {
  buildModel,
  listStaticEndpointProfiles,
  listStaticSubscriptionRuntimeProfiles,
  runtimeAdapterDescriptors,
} from "../src/static-registry"

test("accepted provider facades retain donor identities while cut providers stay absent", () => {
  assert.deepEqual(Object.keys(Providers).sort(), ["Anthropic", "Google", "OpenAI", "OpenAICompatible", "XAI"])
  assert.equal(OpenAI.id, "openai")
  assert.equal(OpenAI.routes.length, 2)
  assert.equal("responsesWebSocket" in OpenAI, false)
  assert.equal("Azure" in Providers, false)
  assert.equal("AmazonBedrock" in Providers, false)
  assert.equal("GitHubCopilot" in Providers, false)
})

test("the static PDO registry binds every executable target to one fixed endpoint profile", () => {
  const profiles = listStaticEndpointProfiles()
  assert.equal(profiles.length, 9)
  assert.equal(new Set(profiles.map((profile) => profile.endpointProfileId)).size, profiles.length)
  assert.equal(new Set(profiles.map((profile) => `${profile.providerId}:${profile.endpointProfileId}`)).size, profiles.length)
  assert.ok(profiles.every((profile) => profile.redirectPolicy === "forbid" && profile.baseUrl.startsWith("https://")))
  assert.throws(() => buildModel({
    adapterId: "opencode.http.openai-responses",
    providerId: "openai",
    modelId: "unreviewed-model",
    endpointProfileId: "openai.official",
    apiKey: "test-only-key",
  }), /provider\.runtime_target_unknown/u)
})

test("GLM Standard uses the fixed Z.AI chat endpoint and the released model only", () => {
  const profile = listStaticEndpointProfiles().find((item) => item.endpointProfileId === "zai.official")
  assert.ok(profile)
  assert.equal(profile.baseUrl, "https://api.z.ai/api/paas/v4")
  assert.equal(profile.pathPrefix, "/api/paas/v4/chat/completions")
  assert.equal(profile.authMethodId, "zai.api-key")
  assert.equal(profile.tools, false)
  assert.deepEqual(profile.variantKinds, ["reasoning_effort"])
  assert.deepEqual(profile.modelIds, ["glm-5.3"])
  assert.ok(buildModel({
    adapterId: profile.adapterId, providerId: "zai", modelId: "glm-5.3",
    endpointProfileId: profile.endpointProfileId, apiKey: "fixture-key",
  }))
  assert.throws(() => buildModel({
    adapterId: profile.adapterId, providerId: "zai", modelId: "glm-5.3-flash",
    endpointProfileId: profile.endpointProfileId, apiKey: "fixture-key",
  }), /provider\.runtime_target_unknown/u)
})

test("Codex and Claude subscription descriptors are static and distinct from API adapters", () => {
  const profiles = listStaticSubscriptionRuntimeProfiles()
  assert.deepEqual(profiles.map((profile) => ({
    runtimeProfileId: profile.runtimeProfileId,
    adapterId: profile.adapterId,
    providerId: profile.providerId,
    modelId: profile.modelId,
    protocolVersion: profile.protocolVersion,
  })), [
    {
      runtimeProfileId: "openai.codex-v1",
      adapterId: "openai.codex-subscription",
      providerId: "openai",
      modelId: "gpt-5.4",
      protocolVersion: "codex.app-server.v2",
    },
    {
      runtimeProfileId: "anthropic.claude-code-v1",
      adapterId: "anthropic.claude-code-subscription",
      providerId: "anthropic",
      modelId: "claude-sonnet-4-5",
      protocolVersion: "claude.stream-json.v1",
    },
  ])
  const adapters = runtimeAdapterDescriptors("a".repeat(64))
  const openaiCandidates = adapters.filter((adapter) =>
    adapter.provider_ids.includes("openai") && adapter.model_ids.includes("gpt-5.4")
  )
  assert.deepEqual(openaiCandidates.map((adapter) => adapter.adapter_id), [
    "openai.codex-subscription",
    "opencode.http.openai-responses",
  ])
  assert.deepEqual(openaiCandidates.map((adapter) => adapter.connection_kinds), [
    ["subscription_runtime"],
    ["api_key"],
  ])
  assert.deepEqual(openaiCandidates[0]?.endpoint_profile_ids, [])
  assert.deepEqual(openaiCandidates[1]?.runtime_profile_ids, [])
})

test("OpenAI Responses request lowering preserves the accepted donor contract", async () => {
  const model = buildModel({
    adapterId: "opencode.http.openai-responses",
    providerId: "openai",
    modelId: "gpt-5",
    endpointProfileId: "openai.official",
    apiKey: "test-only-key",
  })
  const prepared = await Effect.runPromise(LLMClient.prepare(LLM.request({
    id: "parity-openai",
    model,
    system: "Keep the answer short.",
    messages: [{ role: "user", content: "Hello" }],
    generation: { maxTokens: 64 },
    tools: [],
    toolChoice: "none",
  })))
  const body = prepared.body as Record<string, unknown>
  assert.equal(prepared.protocol, "openai-responses")
  assert.equal(body.model, "gpt-5")
  assert.equal(body.stream, true)
  assert.equal(body.max_output_tokens, 64)
  assert.equal(model.route.endpoint.baseURL, "https://api.openai.com/v1")
})
