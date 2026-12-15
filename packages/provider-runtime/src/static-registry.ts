import dns from "node:dns/promises"
import { isIP } from "node:net"

import type { Model } from "./adopted/opencode/llm/schema/options"
import * as Anthropic from "./adopted/opencode/llm/providers/anthropic"
import * as Google from "./adopted/opencode/llm/providers/google"
import * as OpenAI from "./adopted/opencode/llm/providers/openai"
import * as OpenAICompatible from "./adopted/opencode/llm/providers/openai-compatible"
import * as XAI from "./adopted/opencode/llm/providers/xai"

declare const __PDO_PROVIDER_TEST_RUNTIME__: boolean

export const PROVIDER_EVENT_VERSION = "pdo.provider-event.v1"
export const PROVIDER_INVOCATION_VERSION = "pdo.provider-invocation.v1"
export const RUNTIME_REVISION = "pdo-provider-runtime:1"
export const SUBSCRIPTION_RUNTIME_REVISION = "pdo.subscription-profile.v1"
export const DONOR_REVISION = "opencode-llm:38e10eb1408feb700021b8e8766fb0ab41bf84e2"

type AdapterKind = "openai" | "anthropic" | "google" | "xai" | "openai-compatible"

export interface StaticEndpointProfile {
  readonly endpointProfileId: string
  readonly adapterId: string
  readonly adapterKind: AdapterKind
  readonly providerId: string
  readonly authMethodId: string
  readonly baseUrl: string
  readonly hostname: string
  readonly pathPrefix: string
  readonly modelIds: readonly string[]
  readonly redirectPolicy: "forbid"
  readonly tools: boolean
  readonly reasoning: boolean
  readonly structuredOutput: boolean
  readonly variantKinds: readonly ("reasoning_effort" | "reasoning_toggle" | "reasoning_budget")[]
}

const profiles = [
  {
    endpointProfileId: "openai.official",
    adapterId: "opencode.http.openai-responses",
    adapterKind: "openai",
    providerId: "openai",
    authMethodId: "openai.api-key",
    baseUrl: "https://api.openai.com/v1",
    hostname: "api.openai.com",
    pathPrefix: "/v1/responses",
    modelIds: ["gpt-4.1-mini", "gpt-5", "gpt-5.4"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  },
  {
    endpointProfileId: "anthropic.official",
    adapterId: "opencode.http.anthropic-messages",
    adapterKind: "anthropic",
    providerId: "anthropic",
    authMethodId: "anthropic.api-key",
    baseUrl: "https://api.anthropic.com/v1",
    hostname: "api.anthropic.com",
    pathPrefix: "/v1/messages",
    modelIds: ["claude-haiku-4-5", "claude-sonnet-4-5", "claude-sonnet-4-6"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_budget"],
  },
  {
    endpointProfileId: "google.gemini-api",
    adapterId: "opencode.http.gemini",
    adapterKind: "google",
    providerId: "google",
    authMethodId: "google.api-key",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta",
    hostname: "generativelanguage.googleapis.com",
    pathPrefix: "/v1beta/models/",
    modelIds: ["gemini-2.5-flash", "gemini-3-flash-preview"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_budget"],
  },
  {
    endpointProfileId: "xai.official",
    adapterId: "opencode.http.xai-responses",
    adapterKind: "xai",
    providerId: "xai",
    authMethodId: "xai.api-key",
    baseUrl: "https://api.x.ai/v1",
    hostname: "api.x.ai",
    pathPrefix: "/v1/responses",
    modelIds: ["grok-4.3"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  },
  {
    endpointProfileId: "deepseek.official",
    adapterId: "opencode.http.deepseek-openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "deepseek",
    authMethodId: "deepseek.api-key",
    baseUrl: "https://api.deepseek.com",
    hostname: "api.deepseek.com",
    pathPrefix: "/chat/completions",
    modelIds: ["deepseek-v4-flash", "deepseek-v4-pro"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: [],
  },
  {
    endpointProfileId: "groq.official",
    adapterId: "opencode.http.groq-openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "groq",
    authMethodId: "groq.api-key",
    baseUrl: "https://api.groq.com/openai/v1",
    hostname: "api.groq.com",
    pathPrefix: "/openai/v1/chat/completions",
    modelIds: ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  },
  {
    endpointProfileId: "togetherai.official",
    adapterId: "opencode.http.togetherai-openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "togetherai",
    authMethodId: "togetherai.api-key",
    baseUrl: "https://api.together.xyz/v1",
    hostname: "api.together.xyz",
    pathPrefix: "/v1/chat/completions",
    modelIds: ["openai/gpt-oss-120b"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  },
  {
    endpointProfileId: "openrouter.official",
    adapterId: "opencode.http.openrouter-openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "openrouter",
    authMethodId: "openrouter.api-key",
    baseUrl: "https://openrouter.ai/api/v1",
    hostname: "openrouter.ai",
    pathPrefix: "/api/v1/chat/completions",
    modelIds: ["z-ai/glm-5.3-flash"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  },
  {
    endpointProfileId: "zai.official",
    adapterId: "opencode.http.zai-openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "zai",
    authMethodId: "zai.api-key",
    baseUrl: "https://api.z.ai/api/paas/v4",
    hostname: "api.z.ai",
    pathPrefix: "/api/paas/v4/chat/completions",
    modelIds: ["glm-5.3"],
    redirectPolicy: "forbid",
    tools: false,
    reasoning: true,
    structuredOutput: false,
    variantKinds: ["reasoning_effort"],
  },
] as const satisfies readonly StaticEndpointProfile[]

export interface StaticSubscriptionRuntimeProfile {
  readonly runtimeProfileId: string
  readonly adapterId: string
  readonly providerId: string
  readonly authMethodId: string
  readonly modelId: string
  readonly dependencyRevision: string
  readonly runtimeRevision: typeof SUBSCRIPTION_RUNTIME_REVISION
  readonly protocolVersion: string
  readonly tools: boolean
  readonly reasoning: boolean
  readonly structuredOutput: boolean
  readonly variantKinds: readonly ("reasoning_effort" | "reasoning_toggle" | "reasoning_budget")[]
}

const subscriptionProfiles = [
  {
    runtimeProfileId: "openai.codex-v1",
    adapterId: "openai.codex-subscription",
    providerId: "openai",
    authMethodId: "openai.codex-subscription",
    modelId: "gpt-5.4",
    dependencyRevision: "npm:@openai/codex@0.147.0",
    runtimeRevision: SUBSCRIPTION_RUNTIME_REVISION,
    protocolVersion: "codex.app-server.v2",
    tools: false,
    reasoning: true,
    structuredOutput: false,
    variantKinds: ["reasoning_effort"],
  },
  {
    runtimeProfileId: "anthropic.claude-code-v1",
    adapterId: "anthropic.claude-code-subscription",
    providerId: "anthropic",
    authMethodId: "anthropic.claude-code-subscription",
    modelId: "claude-sonnet-4-5",
    dependencyRevision: "npm:@anthropic-ai/claude-code@2.1.232",
    runtimeRevision: SUBSCRIPTION_RUNTIME_REVISION,
    protocolVersion: "claude.stream-json.v1",
    tools: false,
    reasoning: true,
    structuredOutput: false,
    variantKinds: ["reasoning_budget"],
  },
] as const satisfies readonly StaticSubscriptionRuntimeProfile[]

const profileById = new Map<string, StaticEndpointProfile>(profiles.map((profile) => [profile.endpointProfileId, profile]))

export const listStaticEndpointProfiles = (): readonly StaticEndpointProfile[] => profiles
export const listStaticSubscriptionRuntimeProfiles = (): readonly StaticSubscriptionRuntimeProfile[] =>
  subscriptionProfiles

const isPrivateIpv4 = (address: string): boolean => {
  const bytes = address.split(".").map(Number)
  if (bytes.length !== 4 || bytes.some((value) => !Number.isInteger(value) || value < 0 || value > 255)) return true
  const [first = -1, second = -1] = bytes
  return first === 0 || first === 10 || first === 127 || (first === 169 && second === 254) ||
    (first === 172 && second >= 16 && second <= 31) || (first === 192 && second === 168) ||
    (first === 100 && second >= 64 && second <= 127) || first >= 224
}

const isPrivateIpv6 = (address: string): boolean => {
  const normalized = address.toLowerCase().split("%")[0] ?? ""
  return normalized === "::" || normalized === "::1" || normalized.startsWith("fc") || normalized.startsWith("fd") ||
    /^(?:fe[89ab])/u.test(normalized) || normalized.startsWith("ff")
}

export const isPublicAddress = (address: string): boolean => {
  const family = isIP(address)
  if (family === 4) return !isPrivateIpv4(address)
  if (family === 6) return !isPrivateIpv6(address)
  return false
}

const validateProductionUrl = (profile: StaticEndpointProfile): void => {
  const url = new URL(profile.baseUrl)
  if (url.protocol !== "https:" || url.username !== "" || url.password !== "" || url.hostname !== profile.hostname) {
    throw new Error("provider.endpoint_profile_invalid")
  }
  if (url.port !== "") throw new Error("provider.endpoint_profile_invalid")
}

export const assertPublicEndpointResolution = async (profile: StaticEndpointProfile): Promise<void> => {
  validateProductionUrl(profile)
  const addresses = await dns.lookup(profile.hostname, { all: true, verbatim: true })
  if (addresses.length === 0 || addresses.some(({ address }) => !isPublicAddress(address))) {
    throw new Error("provider.endpoint_resolution_rejected")
  }
}

const testProfile = (): StaticEndpointProfile => {
  if (!__PDO_PROVIDER_TEST_RUNTIME__ || process.env.PDO_PROVIDER_RUNTIME_TEST_MODE !== "1") {
    throw new Error("provider.endpoint_profile_unknown")
  }
  const value = process.env.PDO_PROVIDER_TEST_BASE_URL
  if (!value) throw new Error("provider.test_endpoint_missing")
  const url = new URL(value)
  if (url.protocol !== "http:" || url.username !== "" || url.password !== "" ||
      (url.hostname !== "127.0.0.1" && url.hostname !== "::1" && url.hostname !== "localhost")) {
    throw new Error("provider.test_endpoint_rejected")
  }
  return {
    endpointProfileId: "pdo.test.openai-compatible",
    adapterId: "opencode.http.openai-compatible",
    adapterKind: "openai-compatible",
    providerId: "pdo-test",
    authMethodId: "pdo-test.api-key",
    baseUrl: url.toString().replace(/\/$/u, ""),
    hostname: url.hostname,
    pathPrefix: `${url.pathname.replace(/\/$/u, "")}/chat/completions`,
    modelIds: ["pdo-test-model"],
    redirectPolicy: "forbid",
    tools: true,
    reasoning: true,
    structuredOutput: true,
    variantKinds: ["reasoning_effort"],
  }
}

export const resolveEndpointProfile = (endpointProfileId: string): StaticEndpointProfile => {
  if (endpointProfileId === "pdo.test.openai-compatible") return testProfile()
  const profile = profileById.get(endpointProfileId)
  if (!profile) throw new Error("provider.endpoint_profile_unknown")
  validateProductionUrl(profile)
  return profile
}

export const buildModel = (input: {
  readonly adapterId: string
  readonly providerId: string
  readonly modelId: string
  readonly endpointProfileId: string
  readonly apiKey: string
}): Model => {
  const profile = resolveEndpointProfile(input.endpointProfileId)
  if (profile.adapterId !== input.adapterId || profile.providerId !== input.providerId ||
      !profile.modelIds.includes(input.modelId)) {
    throw new Error("provider.runtime_target_unknown")
  }
  if (!input.apiKey || input.apiKey.length > 16_384) throw new Error("provider.credential_invalid")
  switch (profile.adapterKind) {
    case "openai":
      return OpenAI.configure({ apiKey: input.apiKey, baseURL: profile.baseUrl }).responses(input.modelId)
    case "anthropic":
      return Anthropic.configure({ apiKey: input.apiKey, baseURL: profile.baseUrl }).model(input.modelId)
    case "google":
      return Google.configure({ apiKey: input.apiKey, baseURL: profile.baseUrl }).model(input.modelId)
    case "xai":
      return XAI.configure({ apiKey: input.apiKey, baseURL: profile.baseUrl }).responses(input.modelId)
    case "openai-compatible":
      return OpenAICompatible.configure({
        apiKey: input.apiKey,
        baseURL: profile.baseUrl,
        provider: profile.providerId,
      }).model(input.modelId)
  }
}

export const runtimeAdapterDescriptors = (runtimeArtifactSha256: string) => {
  const grouped = new Map<string, StaticEndpointProfile[]>()
  for (const profile of profiles) {
    const existing = grouped.get(profile.adapterId) ?? []
    existing.push(profile)
    grouped.set(profile.adapterId, existing)
  }
  const endpointAdapters = [...grouped.entries()].sort(([left], [right]) => left.localeCompare(right)).map(([adapterId, members]) => ({
    adapter_id: adapterId,
    capability: "llm" as const,
    provider_ids: members.map((profile) => profile.providerId).sort(),
    model_ids: [...new Set(members.flatMap((profile) => [...profile.modelIds]))].sort(),
    connection_kinds: ["api_key" as const],
    auth_method_ids: members.map((profile) => profile.authMethodId).sort(),
    streaming: true,
    cancellation: true,
    session_affinity: true,
    dependency_revision: DONOR_REVISION,
    runtime_revision: RUNTIME_REVISION,
    runtime_artifact_sha256: runtimeArtifactSha256,
    endpoint_profile_ids: members.map((profile) => profile.endpointProfileId).sort(),
    runtime_profile_ids: [],
    redirect_policy: "forbid" as const,
    input_modalities: ["text"],
    output_modalities: ["text"],
    tools: members.every((profile) => profile.tools),
    reasoning: members.every((profile) => profile.reasoning),
    structured_output: members.every((profile) => profile.structuredOutput),
    variant_kinds: [...new Set(members.flatMap((profile) => [...profile.variantKinds]))].sort(),
    protocol_version: adapterId,
    event_version: PROVIDER_EVENT_VERSION,
  }))
  const subscriptionAdapters = subscriptionProfiles.map((profile) => ({
    adapter_id: profile.adapterId,
    capability: "llm" as const,
    provider_ids: [profile.providerId],
    model_ids: [profile.modelId],
    connection_kinds: ["subscription_runtime" as const],
    auth_method_ids: [profile.authMethodId],
    streaming: true,
    cancellation: true,
    session_affinity: true,
    dependency_revision: profile.dependencyRevision,
    runtime_revision: profile.runtimeRevision,
    runtime_artifact_sha256: runtimeArtifactSha256,
    endpoint_profile_ids: [],
    runtime_profile_ids: [profile.runtimeProfileId],
    redirect_policy: "forbid" as const,
    input_modalities: ["text"],
    output_modalities: ["text"],
    tools: profile.tools,
    reasoning: profile.reasoning,
    structured_output: profile.structuredOutput,
    variant_kinds: [...profile.variantKinds],
    protocol_version: profile.protocolVersion,
    event_version: PROVIDER_EVENT_VERSION,
  }))
  return [...endpointAdapters, ...subscriptionAdapters]
    .sort((left, right) => left.adapter_id.localeCompare(right.adapter_id))
}
