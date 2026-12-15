import {createHash} from "node:crypto"
import {z} from "zod"

import {
  type CredentialSchemaDescriptor,
  type LlmCatalogArtifact,
  type LlmModelDescriptor,
  type LlmRuntimeManifest,
  PROVIDER_CATALOG_SCHEMA_VERSION,
  type ProviderDescriptor,
  type RuntimeAdapterDescriptor,
  type SttModelDescriptor,
  type TtsServiceDescriptor,
  type TtsVoiceDescriptor,
  type VoiceRuntimeManifest,
  type VoiceServicesArtifact,
} from "./contracts.js"
import {
  CatalogValidationError,
  parseLlmCatalog,
  parseLlmRuntimeManifest,
  parseVoiceRuntimeManifest,
  parseVoiceServices,
} from "./validation.js"
import {bytewiseCompare} from "./revision.js"

const CompositionInputSchema = z.strictObject({
  llmCatalog: z.unknown(),
  llmRuntime: z.unknown(),
  voiceServices: z.unknown().nullable(),
  voiceRuntime: z.unknown().nullable(),
})

export interface ProviderCatalogCompositionInput {
  readonly llmCatalog: unknown
  readonly llmRuntime: unknown
  readonly voiceServices: unknown | null
  readonly voiceRuntime: unknown | null
}

export interface ProviderCatalogComposition {
  readonly schema_version: typeof PROVIDER_CATALOG_SCHEMA_VERSION
  readonly schema_hash: string
  readonly composition_revision: string
  readonly component_revisions: {
    readonly llm_catalog_revision: string
    readonly llm_runtime_revision: string
    readonly speech_catalog_revision: string | null
    readonly speech_runtime_revision: string | null
  }
  readonly component_hashes: {
    readonly llm_catalog: string
    readonly llm_runtime: string
    readonly voice_services: string | null
    readonly voice_runtime: string | null
  }
  readonly providers: readonly ProviderDescriptor[]
  readonly credential_schemas: readonly CredentialSchemaDescriptor[]
  readonly llm_models: readonly LlmModelDescriptor[]
  readonly stt_models: readonly SttModelDescriptor[]
  readonly tts_services: readonly TtsServiceDescriptor[]
  readonly tts_voices: readonly TtsVoiceDescriptor[]
  readonly adapters: readonly RuntimeAdapterDescriptor[]
}

function canonicalValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalValue)
  if (value === null || typeof value !== "object") return value
  return Object.fromEntries(
    Object.entries(value)
      .sort(([left], [right]) => bytewiseCompare(left, right))
      .map(([key, nested]) => [key, canonicalValue(nested)]),
  )
}

export function canonicalJson(value: unknown): string {
  return JSON.stringify(canonicalValue(value))
}

function contentHash(value: unknown): string {
  return createHash("sha256").update(canonicalJson(value), "utf8").digest("hex")
}

function sorted<T>(values: readonly T[], identity: (value: T) => string): T[] {
  return [...values].sort((left, right) => bytewiseCompare(identity(left), identity(right)))
}

function providerIdentity(provider: ProviderDescriptor): string {
  return canonicalJson({
    display_name: provider.display_name,
    documentation_url: provider.documentation_url ?? null,
    declared_environment_names: [...provider.declared_environment_names].sort(bytewiseCompare),
    connection_kinds: [...provider.connection_kinds].sort(bytewiseCompare),
    auth_methods: sorted(provider.auth_methods, (method) => method.auth_method_id),
  })
}

function mergeProviders(
  llmProviders: readonly ProviderDescriptor[],
  voiceProviders: readonly ProviderDescriptor[],
): ProviderDescriptor[] {
  const providers = new Map<string, ProviderDescriptor>()
  for (const provider of [...llmProviders, ...voiceProviders]) {
    const existing = providers.get(provider.provider_id)
    if (existing === undefined) {
      providers.set(provider.provider_id, provider)
      continue
    }
    if (providerIdentity(existing) !== providerIdentity(provider)) {
      throw new CatalogValidationError(`provider identity conflict: ${provider.provider_id}`)
    }
    providers.set(provider.provider_id, {
      ...existing,
      capabilities: [...new Set([...existing.capabilities, ...provider.capabilities])].sort(),
    })
  }
  return sorted([...providers.values()], (provider) => provider.provider_id)
}

function mergeCredentialSchemas(
  llmSchemas: readonly CredentialSchemaDescriptor[],
  voiceSchemas: readonly CredentialSchemaDescriptor[],
): CredentialSchemaDescriptor[] {
  const schemas = new Map<string, CredentialSchemaDescriptor>()
  for (const schema of [...llmSchemas, ...voiceSchemas]) {
    const identity = `${schema.schema_id}@${schema.version}`
    const existing = schemas.get(identity)
    if (existing !== undefined && canonicalJson(existing) !== canonicalJson(schema)) {
      throw new CatalogValidationError(`credential schema conflict: ${identity}`)
    }
    schemas.set(identity, schema)
  }
  return sorted([...schemas.values()], (schema) => `${schema.schema_id}@${schema.version}`)
}

function assertAdapterReferences(
  adapters: readonly RuntimeAdapterDescriptor[],
  providers: readonly ProviderDescriptor[],
  llmModels: readonly LlmModelDescriptor[],
  sttModels: readonly SttModelDescriptor[],
  ttsServices: readonly TtsServiceDescriptor[],
  ttsVoices: readonly TtsVoiceDescriptor[],
): void {
  const providerById = new Map(providers.map((provider) => [provider.provider_id, provider]))
  const llmTargets = new Set(llmModels.map((model) => `${model.provider_id}\0${model.model_id}`))
  const sttTargets = new Set(sttModels.map((model) =>
    `${model.provider_id}\0${model.service_id}\0${model.model_id}`,
  ))
  const sttServices = new Set(sttModels.map((model) => `${model.provider_id}\0${model.service_id}`))
  const ttsTargets = new Set(ttsServices.flatMap((service) =>
    service.model_ids.map((modelId) => `${service.provider_id}\0${service.service_id}\0${modelId}`),
  ))
  const ttsServiceTargets = new Set(ttsServices.map((service) =>
    `${service.provider_id}\0${service.service_id}`,
  ))
  const ttsVoiceTargets = new Set(ttsVoices.map((voice) =>
    `${voice.provider_id}\0${voice.service_id}\0${voice.voice_id}`,
  ))

  for (const adapter of adapters) {
    for (const providerId of adapter.provider_ids) {
      const provider = providerById.get(providerId)
      if (provider === undefined) {
        throw new CatalogValidationError(`adapter ${adapter.adapter_id} provider is not cataloged: ${providerId}`)
      }
      if (!adapter.connection_kinds.some((kind) => provider.connection_kinds.includes(kind))) {
        throw new CatalogValidationError(
          `adapter ${adapter.adapter_id} has no compatible connection kind for provider: ${providerId}`,
        )
      }
      const matchingAuthMethod = provider.auth_methods.some((method) =>
        adapter.auth_method_ids.includes(method.auth_method_id) &&
        method.connection_kinds.some((kind) => adapter.connection_kinds.includes(kind)),
      )
      if (!matchingAuthMethod) {
        throw new CatalogValidationError(
          `adapter ${adapter.adapter_id} has no compatible auth method for provider: ${providerId}`,
        )
      }
    }

    for (const authMethodId of adapter.auth_method_ids) {
      const declared = adapter.provider_ids.some((providerId) => {
        const provider = providerById.get(providerId)
        return provider?.auth_methods.some((method) =>
          method.auth_method_id === authMethodId &&
          method.connection_kinds.some((kind) => adapter.connection_kinds.includes(kind)),
        ) ?? false
      })
      if (!declared) {
        throw new CatalogValidationError(
          `adapter ${adapter.adapter_id} auth method is not cataloged in its provider boundary: ${authMethodId}`,
        )
      }
    }

    if (adapter.capability === "llm") {
      for (const providerId of adapter.provider_ids) {
        for (const modelId of adapter.model_ids) {
          if (!llmTargets.has(`${providerId}\0${modelId}`)) {
            throw new CatalogValidationError(
              `adapter ${adapter.adapter_id} model is not cataloged in its provider boundary: ${providerId}/${modelId}`,
            )
          }
        }
      }
    } else {
      const knownModels = adapter.capability === "stt" ? sttTargets : ttsTargets
      for (const providerId of adapter.provider_ids) {
        for (const serviceId of adapter.service_ids) {
          for (const modelId of adapter.model_ids) {
            if (!knownModels.has(`${providerId}\0${serviceId}\0${modelId}`)) {
              throw new CatalogValidationError(
                `adapter ${adapter.adapter_id} model is not cataloged in its provider-scoped service boundary: ${providerId}/${serviceId}/${modelId}`,
              )
            }
          }
        }
      }
    }

    if (adapter.capability !== "llm") {
      const knownServices = adapter.capability === "stt" ? sttServices : ttsServiceTargets
      for (const serviceId of adapter.service_ids) {
        if (!adapter.provider_ids.some((providerId) => knownServices.has(`${providerId}\0${serviceId}`))) {
          throw new CatalogValidationError(
            `adapter ${adapter.adapter_id} service is not cataloged in its provider boundary: ${serviceId}`,
          )
        }
      }
    }

    if (adapter.capability === "tts") {
      for (const providerId of adapter.provider_ids) {
        for (const serviceId of adapter.service_ids) {
          for (const voiceId of adapter.voice_ids) {
            if (!ttsVoiceTargets.has(`${providerId}\0${serviceId}\0${voiceId}`)) {
              throw new CatalogValidationError(
                `adapter ${adapter.adapter_id} voice is not cataloged in its provider-scoped service boundary: ${providerId}/${serviceId}/${voiceId}`,
              )
            }
          }
        }
      }
    }
  }
}

function revisionPreimage(
  llmCatalog: LlmCatalogArtifact,
  llmRuntime: LlmRuntimeManifest,
  voiceServices: VoiceServicesArtifact | null,
  voiceRuntime: VoiceRuntimeManifest | null,
): Array<Record<string, string | null>> {
  return [
    {
      path: "packages/provider-catalog/generated/llm-catalog.v1.json",
      schema_version: llmCatalog.schema_version,
      source_revision: llmCatalog.source_revision,
      content_hash: contentHash(llmCatalog),
    },
    {
      path: "packages/provider-runtime/dist/llm-adapter-manifest.v1.json",
      schema_version: llmRuntime.schema_version,
      source_revision: llmRuntime.source_revision,
      content_hash: contentHash(llmRuntime),
    },
    {
      path: "services/api/app/catalogs/voice-services.v1.json",
      schema_version: voiceServices?.schema_version ?? null,
      source_revision: voiceServices?.source_revision ?? null,
      content_hash: voiceServices === null ? null : contentHash(voiceServices),
    },
    {
      path: "services/api/app/catalogs/voice-runtime-manifest.v1.json",
      schema_version: voiceRuntime?.schema_version ?? null,
      source_revision: voiceRuntime?.source_revision ?? null,
      content_hash: voiceRuntime === null ? null : contentHash(voiceRuntime),
    },
  ]
}

export function composeProviderCatalog(
  rawInput: ProviderCatalogCompositionInput,
  expectedSchemaHash: string,
): ProviderCatalogComposition {
  let input: z.infer<typeof CompositionInputSchema>
  try {
    input = CompositionInputSchema.parse(rawInput)
  } catch (error) {
    throw new CatalogValidationError(error instanceof Error ? error.message : String(error))
  }

  const llmCatalog = parseLlmCatalog(input.llmCatalog, expectedSchemaHash)
  const llmRuntime = parseLlmRuntimeManifest(input.llmRuntime, expectedSchemaHash)
  const voiceServices = input.voiceServices === null ? null : parseVoiceServices(input.voiceServices, expectedSchemaHash)
  const voiceRuntime = input.voiceRuntime === null ? null : parseVoiceRuntimeManifest(input.voiceRuntime, expectedSchemaHash)

  const providers = mergeProviders(llmCatalog.providers, voiceServices?.providers ?? [])
  const credentialSchemas = mergeCredentialSchemas(
    llmCatalog.credential_schemas,
    voiceServices?.credential_schemas ?? [],
  )
  const llmModels = sorted(llmCatalog.llm_models, (model) => `${model.provider_id}:${model.model_id}`)
  const sttModels = sorted(voiceServices?.stt_models ?? [], (model) => `${model.provider_id}:${model.service_id}:${model.model_id}`)
  const ttsServices = sorted(voiceServices?.tts_services ?? [], (service) => `${service.provider_id}:${service.service_id}`)
  const ttsVoices = sorted(voiceServices?.tts_voices ?? [], (voice) => `${voice.provider_id}:${voice.service_id}:${voice.voice_id}`)
  const adapters = sorted(
    [...llmRuntime.adapters, ...(voiceRuntime?.adapters ?? [])] as RuntimeAdapterDescriptor[],
    (adapter) => adapter.adapter_id,
  )

  const adapterIds = new Set<string>()
  for (const adapter of adapters) {
    if (adapterIds.has(adapter.adapter_id)) {
      throw new CatalogValidationError(`duplicate adapter id across runtime manifests: ${adapter.adapter_id}`)
    }
    adapterIds.add(adapter.adapter_id)
  }

  assertAdapterReferences(adapters, providers, llmModels, sttModels, ttsServices, ttsVoices)
  const preimage = revisionPreimage(llmCatalog, llmRuntime, voiceServices, voiceRuntime)
  const hashes = Object.fromEntries(preimage.map((item) => [item.path, item.content_hash]))

  return {
    schema_version: PROVIDER_CATALOG_SCHEMA_VERSION,
    schema_hash: expectedSchemaHash,
    composition_revision: createHash("sha256").update(canonicalJson(preimage), "utf8").digest("hex"),
    component_revisions: {
      llm_catalog_revision: llmCatalog.source_revision,
      llm_runtime_revision: llmRuntime.source_revision,
      speech_catalog_revision: voiceServices?.source_revision ?? null,
      speech_runtime_revision: voiceRuntime?.source_revision ?? null,
    },
    component_hashes: {
      llm_catalog: hashes["packages/provider-catalog/generated/llm-catalog.v1.json"]!,
      llm_runtime: hashes["packages/provider-runtime/dist/llm-adapter-manifest.v1.json"]!,
      voice_services: hashes["services/api/app/catalogs/voice-services.v1.json"] ?? null,
      voice_runtime: hashes["services/api/app/catalogs/voice-runtime-manifest.v1.json"] ?? null,
    },
    providers,
    credential_schemas: credentialSchemas,
    llm_models: llmModels,
    stt_models: sttModels,
    tts_services: ttsServices,
    tts_voices: ttsVoices,
    adapters,
  }
}
