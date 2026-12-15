import {readFileSync} from "node:fs"
import path from "node:path"

import {
  CredentialSchemaDescriptorSchema,
  PROVIDER_CATALOG_SCHEMA_VERSION,
  ProviderDescriptorSchema,
  type CredentialSchemaDescriptor,
  type LlmCatalogArtifact,
  type LlmModelDescriptor,
  type ProviderDescriptor,
} from "./contracts.js"
import {parseLlmCatalog} from "./validation.js"
import {
  parseModelsDevBaseModel,
  parseModelsDevProvider,
  parseModelsDevProviderModel,
  parseModelsDevToml,
  parseResolvedModelsDevModel,
  type ModelsDevBaseModel,
  type ModelsDevProviderModel,
  type ResolvedModelsDevModel,
} from "./modelsdev-schema.js"
import {
  loadModelsDevSource,
  ModelsDevLogicalTargetMissingError,
  type ModelsDevPathRecord,
  type ModelsDevSource,
} from "./modelsdev-source.js"
import {bytewiseCompare, modelsDevCatalogRevision, sha256Bytes, stableJsonText} from "./revision.js"

export const MODELS_DEV_PINNED_COMMIT = "78bdefe1cf8776427a1c6702116c3139bc700ebb"
export const MODELS_DEV_PINNED_TREE = "bb7776578b812488b17a1e60e4cc3b0aa77756fc"
export const MODELS_DEV_PINNED_COMMIT_TIMESTAMP = "2026-08-28T12:08:08Z"
export const MODELS_DEV_IMPORTER_VERSION = "pdo-modelsdev-import-v1"

interface ApiOverlay {
  readonly subscriptionAuthMethod?: string
}

const API_OVERLAYS: Readonly<Record<string, ApiOverlay>> = {
  openai: {subscriptionAuthMethod: "openai.codex-subscription"},
  anthropic: {subscriptionAuthMethod: "anthropic.claude-code-subscription"},
  google: {subscriptionAuthMethod: "google.gemini-cli-subscription"},
  xai: {},
  deepseek: {},
  groq: {},
  togetherai: {},
  openrouter: {},
  zai: {},
}

export interface ModelsDevGeneratedManifest {
  readonly schema_version: 1
  readonly descriptor_schema_hash: string
  readonly donor_commit: string
  readonly donor_commit_timestamp: string
  readonly donor_tree: string
  readonly importer_version: string
  readonly source_manifest_sha256: string
  readonly catalog_sha256: string
  readonly catalog_revision: string
  readonly counts: {
    readonly providers: number
    readonly provider_model_sources: number
    readonly provider_models: number
    readonly lab_model_sources: number
    readonly lab_models: number
    readonly symlinks: number
    readonly paths: number
    readonly windows_incompatible_paths: number
  }
  readonly omitted_provider_models: ReadonlyArray<{
    readonly source_path: string
    readonly reason: "missing_logical_target" | "non_llm_target"
    readonly detail: string
  }>
  readonly warnings: readonly string[]
}

export interface ModelsDevGenerationResult {
  readonly catalog: LlmCatalogArtifact
  readonly catalogText: string
  readonly manifest: ModelsDevGeneratedManifest
  readonly manifestText: string
}

export interface ModelsDevGenerationOptions {
  readonly custodyRoot: string
  readonly schemaHash: string
  readonly donorCommit?: string
}

function recordMap(source: ModelsDevSource): Map<string, ModelsDevPathRecord> {
  return new Map(source.records.map((record) => [source.logicalPath(record), record]))
}

function parseSource<T>(logicalPath: string, parse: () => T): T {
  try {
    return parse()
  } catch (error) {
    throw new Error(`invalid Models.dev source ${logicalPath}: ${String(error)}`, {cause: error})
  }
}

function deepMerge(base: unknown, override: unknown): unknown {
  if (
    base !== null &&
    override !== null &&
    typeof base === "object" &&
    typeof override === "object" &&
    !Array.isArray(base) &&
    !Array.isArray(override)
  ) {
    const result: Record<string, unknown> = structuredClone(base as Record<string, unknown>)
    for (const [key, value] of Object.entries(override as Record<string, unknown>)) {
      if (value === undefined) continue
      result[key] = key in result ? deepMerge(result[key], value) : structuredClone(value)
    }
    return result
  }
  return structuredClone(override)
}

function applyOmit(target: Record<string, unknown>, omitPaths: readonly string[]): void {
  for (const omitPath of omitPaths) {
    const parts = omitPath.split(".")
    if (parts.some((part) => !part)) throw new Error(`invalid base_model_omit path: ${omitPath}`)
    const parents: Array<{value: Record<string, unknown>; key: string}> = []
    let current = target
    let missing = false
    for (const part of parts.slice(0, -1)) {
      const next = current[part]
      if (next === null || typeof next !== "object" || Array.isArray(next)) {
        missing = true
        break
      }
      parents.push({value: current, key: part})
      current = next as Record<string, unknown>
    }
    if (missing) continue
    const final = parts.at(-1)!
    delete current[final]
    for (const parent of parents.reverse()) {
      const value = parent.value[parent.key]
      if (value !== null && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length === 0) {
        delete parent.value[parent.key]
      }
    }
  }
}

function inheritableBaseModel(base: ModelsDevBaseModel): Record<string, unknown> {
  const record = structuredClone(base) as Record<string, unknown>
  for (const key of ["benchmarks", "license", "links", "weights"]) delete record[key]
  return Object.fromEntries(Object.entries(record).filter(([, value]) => value !== undefined))
}

function resolveProviderModel(
  authored: ModelsDevProviderModel,
  baseModels: ReadonlyMap<string, ModelsDevBaseModel>,
  logicalPath: string,
): ResolvedModelsDevModel {
  const {base_model: baseModelId, base_model_omit: omit = [], ...overrides} = authored
  let merged: Record<string, unknown>
  if (baseModelId === undefined) {
    merged = structuredClone(overrides)
  } else {
    const base = baseModels.get(baseModelId)
    if (base === undefined) throw new Error(`unknown base_model ${baseModelId}: ${logicalPath}`)
    merged = deepMerge(inheritableBaseModel(base), overrides) as Record<string, unknown>
    applyOmit(merged, omit)
  }
  return parseResolvedModelsDevModel(merged)
}

type MappedCostRate = Omit<
  NonNullable<LlmModelDescriptor["costs"]>,
  "currency" | "context_over_200k" | "tiers"
>

function costRate(cost: Record<string, unknown>): MappedCostRate {
  const mapped: MappedCostRate = {
    input_per_million: Number(cost.input),
    output_per_million: Number(cost.output),
  }
  const optional = [
    ["reasoning", "reasoning_per_million"],
    ["cache_read", "cache_read_per_million"],
    ["cache_write", "cache_write_per_million"],
    ["input_audio", "input_audio_per_million"],
    ["output_audio", "output_audio_per_million"],
  ] as const
  for (const [source, destination] of optional) {
    if (typeof cost[source] === "number") {
      Object.assign(mapped, {[destination]: cost[source]})
    }
  }
  return mapped
}

function mapCosts(model: ResolvedModelsDevModel): LlmModelDescriptor["costs"] {
  if (model.cost === undefined) return undefined
  const raw = model.cost as unknown as Record<string, unknown>
  const mapped: NonNullable<LlmModelDescriptor["costs"]> = {
    currency: "USD",
    ...costRate(raw),
  } as NonNullable<LlmModelDescriptor["costs"]>
  if (raw.context_over_200k !== undefined) {
    mapped.context_over_200k = costRate(raw.context_over_200k as Record<string, unknown>)
  }
  if (Array.isArray(raw.tiers)) {
    mapped.tiers = raw.tiers.map((tier) => {
      const record = tier as Record<string, unknown>
      const config = record.tier as Record<string, unknown>
      return {context_tokens: Number(config.size), ...costRate(record)}
    })
  }
  return mapped
}

function modelVariants(model: ResolvedModelsDevModel): LlmModelDescriptor["variants"] {
  const variants = new Map<string, LlmModelDescriptor["variants"][number]>()
  const add = (variant: LlmModelDescriptor["variants"][number]): void => {
    const existing = variants.get(variant.variant_id)
    if (existing !== undefined && JSON.stringify(existing) !== JSON.stringify(variant)) {
      throw new Error(`conflicting Models.dev reasoning variant: ${variant.variant_id}`)
    }
    variants.set(variant.variant_id, variant)
  }
  for (const option of model.reasoning_options ?? []) {
    if (option.type === "effort") {
      for (const value of option.values) {
        const id = value === null ? "none" : value
        add({
          variant_id: id,
          label: id === "none" ? "No reasoning" : `${id[0]!.toUpperCase()}${id.slice(1)} reasoning`,
          kind: "reasoning_effort",
          effort: id,
        })
      }
    } else if (option.type === "toggle") {
      add({
        variant_id: "enabled",
        label: "Reasoning enabled",
        kind: "reasoning_toggle",
        enabled: true,
      })
      add({
        variant_id: "disabled",
        label: "Reasoning disabled",
        kind: "reasoning_toggle",
        enabled: false,
      })
    } else {
      add({
        variant_id: "budget",
        label: "Reasoning token budget",
        kind: "reasoning_budget",
        ...(option.min === undefined ? {} : {minimum_tokens: option.min}),
        ...(option.max === undefined ? {} : {maximum_tokens: option.max}),
      })
    }
  }
  return [...variants.values()]
    .sort((left, right) => bytewiseCompare(left.variant_id, right.variant_id))
}

function sourceProvenance(
  revision: string,
  logicalPath: string,
  record: ModelsDevPathRecord,
): {source: string; revision: string; source_path: string; source_hash: string} {
  return {
    source: "models.dev",
    revision,
    source_path: logicalPath,
    source_hash: record.sha256,
  }
}

function credentialSchema(providerId: string, revision: string): CredentialSchemaDescriptor {
  return CredentialSchemaDescriptorSchema.parse({
    schema_id: `${providerId}.api-key.v1`,
    version: 1,
    fields: [{
      field_id: "api_key",
      input_kind: "secret",
      required: true,
      label: "API key",
      help: `Stored encrypted for the ${providerId} organization connection and never returned after submission.`,
    }],
    provenance: {source: "pdo", revision},
  })
}

function providerDescriptor(
  providerId: string,
  source: ReturnType<typeof parseModelsDevProvider>,
  revision: string,
  logicalPath: string,
  record: ModelsDevPathRecord,
): ProviderDescriptor {
  const overlay = API_OVERLAYS[providerId]
  const credential = overlay === undefined ? null : credentialSchema(providerId, revision)
  const authMethods: Array<Record<string, unknown>> = []
  if (credential !== null) {
    authMethods.push({
      auth_method_id: `${providerId}.api-key`,
      connection_kinds: ["api_key"],
      credential_schema_id: credential.schema_id,
      credential_schema_version: credential.version,
      provenance: {source: "pdo", revision},
    })
  }
  if (overlay?.subscriptionAuthMethod !== undefined) {
    authMethods.push({
      auth_method_id: overlay.subscriptionAuthMethod,
      connection_kinds: ["subscription_runtime"],
      provenance: {source: "pdo", revision},
    })
  }
  return ProviderDescriptorSchema.parse({
    provider_id: providerId,
    display_name: source.name,
    documentation_url: source.doc,
    declared_environment_names: [...source.env].sort(bytewiseCompare),
    capabilities: ["llm"],
    connection_kinds: overlay?.subscriptionAuthMethod === undefined
      ? ["api_key"]
      : ["api_key", "subscription_runtime"],
    auth_methods: authMethods,
    provenance: sourceProvenance(revision, logicalPath, record),
  })
}

function llmDescriptor(
  providerId: string,
  modelId: string,
  model: ResolvedModelsDevModel,
  revision: string,
  logicalPath: string,
  record: ModelsDevPathRecord,
): LlmModelDescriptor {
  const status = model.status === "deprecated"
    ? "deprecated"
    : model.status === "alpha" || model.status === "beta"
      ? "preview"
      : "active"
  return {
    capability: "llm",
    provider_id: providerId,
    model_id: modelId,
    display_name: model.name,
    description: model.description,
    family: model.family ?? modelId.split("/")[0] ?? providerId,
    ...(model.knowledge === undefined ? {} : {knowledge_cutoff: model.knowledge}),
    release_date: model.release_date,
    last_updated: model.last_updated,
    open_weights: model.open_weights,
    ...(model.license === undefined ? {} : {license: model.license}),
    modalities: {input: model.modalities.input, output: model.modalities.output},
    limits: {
      context_tokens: model.limit.context,
      ...(model.limit.input === undefined ? {} : {input_tokens: model.limit.input}),
      output_tokens: model.limit.output,
    },
    ...(model.cost === undefined ? {} : {costs: mapCosts(model)}),
    capabilities: {
      tools: model.tool_call,
      vision: model.modalities.input.includes("image"),
      reasoning: model.reasoning,
      structured_output: model.structured_output ?? false,
      attachments: model.attachment,
      temperature: model.temperature ?? true,
    },
    status,
    variants: modelVariants(model),
    provenance: sourceProvenance(revision, logicalPath, record),
  }
}

export function generateModelsDevCatalog(options: ModelsDevGenerationOptions): ModelsDevGenerationResult {
  const donorCommit = options.donorCommit ?? MODELS_DEV_PINNED_COMMIT
  if (donorCommit !== MODELS_DEV_PINNED_COMMIT) {
    throw new Error(`unreviewed Models.dev commit: ${donorCommit}`)
  }
  const source = loadModelsDevSource(options.custodyRoot)
  const records = recordMap(source)
  const revision = `modelsdev:${donorCommit}`

  const baseModels = new Map<string, ModelsDevBaseModel>()
  for (const logicalPath of [...source.baseModelPaths].sort(bytewiseCompare)) {
    const modelId = logicalPath.slice("models/".length, -".toml".length)
    baseModels.set(modelId, parseSource(logicalPath, () =>
      parseModelsDevBaseModel(parseModelsDevToml(source.resolveText(logicalPath))),
    ))
  }

  const providers: ProviderDescriptor[] = []
  const credentialSchemas: CredentialSchemaDescriptor[] = []
  const llmModels: LlmModelDescriptor[] = []
  const omittedProviderModels: Array<{
    source_path: string
    reason: "missing_logical_target" | "non_llm_target"
    detail: string
  }> = []
  const providerNames = new Set<string>()
  for (const providerPath of [...source.providerPaths].sort(bytewiseCompare)) {
    const providerId = providerPath.split("/")[1]!
    const providerSource = parseSource(providerPath, () =>
      parseModelsDevProvider(parseModelsDevToml(source.resolveText(providerPath))),
    )
    const normalizedName = providerSource.name.toLowerCase()
    if (providerNames.has(normalizedName)) throw new Error(`duplicate Models.dev provider name: ${providerSource.name}`)
    providerNames.add(normalizedName)
    const providerRecord = records.get(providerPath)
    if (providerRecord === undefined) throw new Error(`missing provider custody record: ${providerPath}`)
    providers.push(providerDescriptor(providerId, providerSource, revision, providerPath, providerRecord))
    if (API_OVERLAYS[providerId] !== undefined) credentialSchemas.push(credentialSchema(providerId, revision))

    const prefix = `providers/${providerId}/models/`
    const modelPaths = source.providerModelPaths.filter((candidate) => candidate.startsWith(prefix)).sort(bytewiseCompare)
    for (const modelPath of modelPaths) {
      const modelId = modelPath.slice(prefix.length, -".toml".length)
      let sourceText: string
      try {
        sourceText = source.resolveText(modelPath)
      } catch (error) {
        if (!(error instanceof ModelsDevLogicalTargetMissingError)) throw error
        omittedProviderModels.push({
          source_path: modelPath,
          reason: "missing_logical_target",
          detail: error.missingPath,
        })
        continue
      }
      const authored = parseSource(modelPath, () =>
        parseModelsDevProviderModel(parseModelsDevToml(sourceText)),
      )
      const resolved = parseSource(modelPath, () => resolveProviderModel(authored, baseModels, modelPath))
      if (
        !resolved.modalities.output.includes("text") ||
        resolved.limit.context <= 0 ||
        resolved.limit.output <= 0
      ) {
        omittedProviderModels.push({
          source_path: modelPath,
          reason: "non_llm_target",
          detail: `output=${[...resolved.modalities.output].sort(bytewiseCompare).join(",")};context=${resolved.limit.context};output_tokens=${resolved.limit.output}`,
        })
        continue
      }
      const modelRecord = records.get(modelPath)
      if (modelRecord === undefined) throw new Error(`missing model custody record: ${modelPath}`)
      llmModels.push(llmDescriptor(providerId, modelId, resolved, revision, modelPath, modelRecord))
    }
  }

  providers.sort((left, right) => bytewiseCompare(left.provider_id, right.provider_id))
  credentialSchemas.sort((left, right) => bytewiseCompare(left.schema_id, right.schema_id))
  llmModels.sort((left, right) => bytewiseCompare(`${left.provider_id}/${left.model_id}`, `${right.provider_id}/${right.model_id}`))

  const catalog = parseLlmCatalog({
    schema_version: PROVIDER_CATALOG_SCHEMA_VERSION,
    schema_hash: options.schemaHash,
    source_revision: revision,
    providers,
    credential_schemas: credentialSchemas,
    llm_models: llmModels,
  }, options.schemaHash)
  const catalogText = stableJsonText(catalog)
  const catalogSha256 = sha256Bytes(catalogText)
  const manifestBytes = readFileSync(path.join(options.custodyRoot, "source", "paths.jsonl"))
  const manifest: ModelsDevGeneratedManifest = {
    schema_version: 1,
    descriptor_schema_hash: options.schemaHash,
    donor_commit: donorCommit,
    donor_commit_timestamp: MODELS_DEV_PINNED_COMMIT_TIMESTAMP,
    donor_tree: MODELS_DEV_PINNED_TREE,
    importer_version: MODELS_DEV_IMPORTER_VERSION,
    source_manifest_sha256: sha256Bytes(manifestBytes),
    catalog_sha256: catalogSha256,
    catalog_revision: modelsDevCatalogRevision(donorCommit, catalogSha256),
    counts: {
      providers: providers.length,
      provider_model_sources: source.providerModelPaths.length,
      provider_models: llmModels.length,
      lab_model_sources: source.baseModelPaths.length,
      lab_models: baseModels.size,
      symlinks: source.records.filter((record) => record.mode === "120000").length,
      paths: source.records.length,
      windows_incompatible_paths: source.records.filter((record) => source.isWindowsIncompatible(record)).length,
    },
    omitted_provider_models: omittedProviderModels,
    warnings: [
      "Models.dev provider npm and api fields are provenance only and cannot authorize runtime packages or endpoints.",
      "Provider-declared environment names are informational and never credential lookup instructions.",
      ...(omittedProviderModels.length === 0
        ? []
        : [`${omittedProviderModels.length} provider-model source records were omitted with individually recorded reasons.`]),
    ],
  }
  return {catalog, catalogText, manifest, manifestText: stableJsonText(manifest)}
}

export function modelsDevProvenance(
  generated: ModelsDevGenerationResult,
  importedAt: string,
): Record<string, unknown> {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/u.test(importedAt)) {
    throw new Error(`invalid import timestamp: ${importedAt}`)
  }
  const parsedTimestamp = new Date(importedAt)
  if (
    !Number.isFinite(parsedTimestamp.getTime()) ||
    parsedTimestamp.toISOString().replace(".000Z", "Z") !== importedAt
  ) {
    throw new Error(`invalid import timestamp: ${importedAt}`)
  }
  return {
    schema_version: 1,
    upstream: "https://github.com/sst/models.dev",
    donor_commit: generated.manifest.donor_commit,
    donor_commit_timestamp: generated.manifest.donor_commit_timestamp,
    donor_tree: generated.manifest.donor_tree,
    importer_version: generated.manifest.importer_version,
    source_manifest_sha256: generated.manifest.source_manifest_sha256,
    generated_catalog_sha256: generated.manifest.catalog_sha256,
    counts: generated.manifest.counts,
    imported_at: importedAt,
  }
}
