import {createHash} from "node:crypto"
import {readFileSync, writeFileSync} from "node:fs"
import path from "node:path"
import {fileURLToPath, pathToFileURL} from "node:url"
import {z} from "zod"

import {
  CatalogArtifactSchema,
  CredentialSchemaDescriptorSchema,
  LlmCatalogArtifactSchema,
  LlmRuntimeManifestSchema,
  PROVIDER_CATALOG_SCHEMA_VERSION,
  ProviderDescriptorSchema,
  VoiceRuntimeManifestSchema,
  VoiceServicesArtifactSchema,
  type CatalogArtifact,
  type CredentialSchemaDescriptor,
  type LlmCatalogArtifact,
  type LlmRuntimeManifest,
  type ProviderDescriptor,
  type VoiceRuntimeManifest,
  type VoiceServicesArtifact,
} from "./contracts.js"

const FORBIDDEN_AUTHORITY_FIELDS = new Set([
  "base_url",
  "command",
  "credential_value",
  "default_secret",
  "endpoint",
  "env_lookup",
  "executable",
  "import",
  "import_path",
  "package",
  "package_name",
  "secret_value",
  "value",
])

export class CatalogValidationError extends Error {
  override readonly name = "CatalogValidationError"
}

function assertNoForbiddenAuthorityFields(value: unknown, location = "$"): void {
  if (Array.isArray(value)) {
    value.forEach((item, index) => assertNoForbiddenAuthorityFields(item, `${location}[${index}]`))
    return
  }
  if (value === null || typeof value !== "object") return
  for (const [key, nested] of Object.entries(value)) {
    if (FORBIDDEN_AUTHORITY_FIELDS.has(key)) {
      throw new CatalogValidationError(`forbidden runtime authority field ${location}.${key}`)
    }
    assertNoForbiddenAuthorityFields(nested, `${location}.${key}`)
  }
}

function assertUnique<T>(items: readonly T[], key: (item: T) => string, label: string): void {
  const seen = new Set<string>()
  for (const item of items) {
    const identity = key(item)
    if (seen.has(identity)) throw new CatalogValidationError(`duplicate ${label}: ${identity}`)
    seen.add(identity)
  }
}

function assertArtifactHeader(value: unknown, expectedSchemaHash: string): void {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new CatalogValidationError("catalog artifact must be an object")
  }
  const record = value as Record<string, unknown>
  if (record.schema_version !== PROVIDER_CATALOG_SCHEMA_VERSION) {
    throw new CatalogValidationError(`schema_version must be ${PROVIDER_CATALOG_SCHEMA_VERSION}`)
  }
  if (record.schema_hash !== expectedSchemaHash) {
    throw new CatalogValidationError(`schema_hash does not match committed contract: ${String(record.schema_hash)}`)
  }
}

function assertCredentialReferences(
  providers: readonly ProviderDescriptor[],
  credentialSchemas: readonly CredentialSchemaDescriptor[],
): void {
  const schemas = new Set(credentialSchemas.map((schema) => `${schema.schema_id}@${schema.version}`))
  const referencedSchemas = new Set<string>()
  for (const provider of providers) {
    for (const method of provider.auth_methods) {
      for (const connectionKind of method.connection_kinds) {
        if (!provider.connection_kinds.includes(connectionKind)) {
          throw new CatalogValidationError(
            `auth method ${method.auth_method_id} uses connection kind not declared by provider: ${connectionKind}`,
          )
        }
      }
      if (method.credential_schema_id === undefined) continue
      const identity = `${method.credential_schema_id}@${method.credential_schema_version}`
      if (!schemas.has(identity)) {
        throw new CatalogValidationError(
          `auth method ${method.auth_method_id} references unknown credential schema ${identity}`,
        )
      }
      referencedSchemas.add(identity)
    }
  }
  for (const identity of schemas) {
    if (!referencedSchemas.has(identity)) {
      throw new CatalogValidationError(`credential schema is not referenced by an auth method: ${identity}`)
    }
  }
}

function assertProvidersAndCredentials(
  providers: readonly ProviderDescriptor[],
  credentialSchemas: readonly CredentialSchemaDescriptor[],
): void {
  assertUnique(providers, (provider) => provider.provider_id, "provider id")
  assertUnique(
    credentialSchemas,
    (schema) => `${schema.schema_id}@${schema.version}`,
    "credential schema revision",
  )
  assertCredentialReferences(providers, credentialSchemas)
}

function wrapZod<T>(operation: () => T): T {
  try {
    return operation()
  } catch (error) {
    if (error instanceof CatalogValidationError) throw error
    if (error instanceof z.ZodError) throw new CatalogValidationError(error.message)
    throw error
  }
}

export function parseLlmCatalog(value: unknown, expectedSchemaHash: string): LlmCatalogArtifact {
  return wrapZod(() => {
    assertNoForbiddenAuthorityFields(value)
    assertArtifactHeader(value, expectedSchemaHash)
    const artifact = LlmCatalogArtifactSchema.parse(value)
    assertProvidersAndCredentials(artifact.providers, artifact.credential_schemas)
    assertUnique(artifact.llm_models, (model) => `${model.provider_id}:${model.model_id}`, "LLM model id")
    const providerIds = new Set(artifact.providers.map((provider) => provider.provider_id))
    for (const model of artifact.llm_models) {
      if (!providerIds.has(model.provider_id)) {
        throw new CatalogValidationError(`LLM model references unknown provider: ${model.provider_id}`)
      }
    }
    return artifact
  })
}

export function parseVoiceServices(value: unknown, expectedSchemaHash: string): VoiceServicesArtifact {
  return wrapZod(() => {
    assertNoForbiddenAuthorityFields(value)
    assertArtifactHeader(value, expectedSchemaHash)
    const artifact = VoiceServicesArtifactSchema.parse(value)
    assertProvidersAndCredentials(artifact.providers, artifact.credential_schemas)
    assertUnique(artifact.stt_models, (model) => `${model.provider_id}:${model.service_id}:${model.model_id}`, "STT model id")
    assertUnique(artifact.tts_services, (service) => `${service.provider_id}:${service.service_id}`, "TTS service id")
    assertUnique(artifact.tts_voices, (voice) => `${voice.provider_id}:${voice.service_id}:${voice.voice_id}`, "TTS voice id")
    const providerIds = new Set(artifact.providers.map((provider) => provider.provider_id))
    const ttsServices = new Map(
      artifact.tts_services.map((service) => [`${service.provider_id}:${service.service_id}`, service]),
    )
    for (const descriptor of [...artifact.stt_models, ...artifact.tts_services, ...artifact.tts_voices]) {
      if (!providerIds.has(descriptor.provider_id)) {
        throw new CatalogValidationError(`speech descriptor references unknown provider: ${descriptor.provider_id}`)
      }
    }
    for (const voice of artifact.tts_voices) {
      const service = ttsServices.get(`${voice.provider_id}:${voice.service_id}`)
      if (service === undefined || !service.voice_ids.includes(voice.voice_id)) {
        throw new CatalogValidationError(`TTS voice is not declared by service: ${voice.voice_id}`)
      }
      for (const modelId of voice.model_ids) {
        if (!service.model_ids.includes(modelId)) {
          throw new CatalogValidationError(`TTS voice model is not declared by service: ${modelId}`)
        }
      }
    }
    const voiceIds = new Set(
      artifact.tts_voices.map((voice) => `${voice.provider_id}:${voice.service_id}:${voice.voice_id}`),
    )
    for (const service of artifact.tts_services) {
      for (const voiceId of service.voice_ids) {
        if (!voiceIds.has(`${service.provider_id}:${service.service_id}:${voiceId}`)) {
          throw new CatalogValidationError(`TTS service declares unknown voice: ${voiceId}`)
        }
      }
    }
    return artifact
  })
}

export function parseLlmRuntimeManifest(value: unknown, expectedSchemaHash: string): LlmRuntimeManifest {
  return wrapZod(() => {
    assertNoForbiddenAuthorityFields(value)
    assertArtifactHeader(value, expectedSchemaHash)
    const artifact = LlmRuntimeManifestSchema.parse(value)
    assertUnique(artifact.adapters, (adapter) => adapter.adapter_id, "adapter id")
    return artifact
  })
}

export function parseVoiceRuntimeManifest(value: unknown, expectedSchemaHash: string): VoiceRuntimeManifest {
  return wrapZod(() => {
    assertNoForbiddenAuthorityFields(value)
    assertArtifactHeader(value, expectedSchemaHash)
    const artifact = VoiceRuntimeManifestSchema.parse(value)
    assertUnique(artifact.adapters, (adapter) => adapter.adapter_id, "adapter id")
    return artifact
  })
}

export function parseCatalogArtifact(value: unknown, expectedSchemaHash: string): CatalogArtifact {
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    const record = value as Record<string, unknown>
    if ("llm_models" in record) return parseLlmCatalog(value, expectedSchemaHash)
    if ("stt_models" in record) return parseVoiceServices(value, expectedSchemaHash)
    if ("adapters" in record) {
      const adapters = Array.isArray(record.adapters) ? record.adapters : []
      const hasVoice = adapters.some(
        (adapter) => adapter !== null && typeof adapter === "object" && (adapter as Record<string, unknown>).capability !== "llm",
      )
      return hasVoice
        ? parseVoiceRuntimeManifest(value, expectedSchemaHash)
        : parseLlmRuntimeManifest(value, expectedSchemaHash)
    }
  }
  assertNoForbiddenAuthorityFields(value)
  assertArtifactHeader(value, expectedSchemaHash)
  return wrapZod(() => CatalogArtifactSchema.parse(value))
}

export function providerCatalogJsonSchema(): Record<string, unknown> {
  const jsonSchema = z.toJSONSchema(CatalogArtifactSchema, {target: "draft-2020-12"}) as Record<string, unknown>
  return {
    $schema: "https://json-schema.org/draft/2020-12/schema",
    $id: "https://pdo.local/schemas/provider-catalog.v1.schema.json",
    title: "PDO Provider Catalog v1",
    description:
      "Closed capability-neutral schemas for PDO LLM, speech-service, and packaged-runtime catalog artifacts.",
    ...jsonSchema,
  }
}

export function canonicalSchemaText(): string {
  return `${JSON.stringify(providerCatalogJsonSchema(), null, 2)}\n`
}

export function catalogSchemaHash(packageRoot: string): string {
  const schemaPath = path.join(packageRoot, "generated", "contracts", "provider-catalog.v1.schema.json")
  const normalized = readFileSync(schemaPath, "utf8").replace(/\r\n/gu, "\n")
  return createHash("sha256").update(normalized, "utf8").digest("hex")
}

function writeSchemaFromCli(): void {
  const modulePath = fileURLToPath(import.meta.url)
  const invokedPath = process.argv[1] === undefined ? "" : path.resolve(process.argv[1])
  if (invokedPath !== path.resolve(modulePath) || process.argv[2] !== "--write-schema") return
  const packageRoot = path.resolve(path.dirname(modulePath), "../..")
  const outputPath = path.join(packageRoot, "generated", "contracts", "provider-catalog.v1.schema.json")
  writeFileSync(outputPath, canonicalSchemaText(), "utf8")
  process.stdout.write(`${pathToFileURL(outputPath).href}\n`)
}

writeSchemaFromCli()

export {
  CredentialSchemaDescriptorSchema,
  LlmCatalogArtifactSchema,
  LlmRuntimeManifestSchema,
  ProviderDescriptorSchema,
  VoiceRuntimeManifestSchema,
  VoiceServicesArtifactSchema,
}
