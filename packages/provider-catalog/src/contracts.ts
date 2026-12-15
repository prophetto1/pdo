import {z} from "zod"

export const PROVIDER_CATALOG_SCHEMA_VERSION = "pdo.provider-catalog.v1" as const

const addDuplicateIssue = (
  values: readonly string[],
  context: z.RefinementCtx,
  label: string,
): void => {
  const seen = new Set<string>()
  for (const value of values) {
    if (seen.has(value)) {
      context.addIssue({
        code: "custom",
        message: `duplicate ${label}: ${value}`,
      })
    }
    seen.add(value)
  }
}

export const StableIdSchema = z
  .string()
  .min(1)
  .max(128)
  .regex(/^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$/, "invalid stable identifier")

export const ModelIdSchema = z
  .string()
  .min(1)
  .max(256)
  .regex(/^[^\s\u0000-\u001f\u007f\\]+$/u, "invalid model identifier")
  .refine((value) => !value.startsWith("/") && !value.split("/").includes(".."), {
    message: "model identifier must not be absolute or contain traversal segments",
  })

const HashSchema = z.string().regex(/^[a-f0-9]{64}$/u, "expected lowercase SHA-256")
const RevisionSchema = z.string().min(1).max(256)
const CapabilitySchema = z.enum(["llm", "stt", "tts"])
const ConnectionKindSchema = z.enum(["api_key", "subscription_runtime", "gateway", "local_runtime"])
const StatusSchema = z.enum(["active", "preview", "deprecated", "disabled"])
const HttpUrlSchema = z
  .httpUrl()
  .max(2048)
  .regex(/^https?:\/\/[^/?#\s]+/u)
  .refine((value) => {
    const parsed = new URL(value)
    return parsed.username === "" && parsed.password === ""
  }, {message: "documentation URL must not contain credentials"})
const CatalogDateSchema = z
  .string()
  .regex(/^\d{4}-\d{2}(?:-\d{2})?$/u, "expected YYYY-MM or YYYY-MM-DD")
  .refine((value) => {
    const [year, month, day] = value.split("-").map(Number)
    if (year === undefined || year < 1 || month === undefined || month < 1 || month > 12) return false
    if (day === undefined) return true
    const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
    const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return day >= 1 && day <= days[month - 1]!
  }, {message: "invalid calendar date"})

const uniqueStableIds = (label: string) =>
  z.array(StableIdSchema).min(1).superRefine((values, context) => addDuplicateIssue(values, context, label))

const uniqueStableIdsAllowEmpty = (label: string) =>
  z.array(StableIdSchema).superRefine((values, context) => addDuplicateIssue(values, context, label))

const uniqueModelIds = (label: string) =>
  z.array(ModelIdSchema).min(1).superRefine((values, context) => addDuplicateIssue(values, context, label))

const uniqueStrings = (label: string) =>
  z.array(z.string().min(1).max(128)).min(1).superRefine((values, context) =>
    addDuplicateIssue(values, context, label),
  )

export const ProvenanceSchema = z.strictObject({
  source: z.string().min(1).max(128),
  revision: RevisionSchema,
  source_path: z.string().min(1).max(512).optional(),
  source_hash: HashSchema.optional(),
})

export const AuthMethodDescriptorSchema = z.strictObject({
  auth_method_id: StableIdSchema,
  connection_kinds: z
    .array(ConnectionKindSchema)
    .min(1)
    .superRefine((values, context) => addDuplicateIssue(values, context, "connection kind")),
  credential_schema_id: StableIdSchema.optional(),
  credential_schema_version: z.number().int().positive().optional(),
  provenance: ProvenanceSchema,
}).superRefine((value, context) => {
  if ((value.credential_schema_id === undefined) !== (value.credential_schema_version === undefined)) {
    context.addIssue({
      code: "custom",
      message: "credential schema id and version must be supplied together",
    })
  }
})

export const CredentialFieldSchema = z.strictObject({
  field_id: StableIdSchema,
  input_kind: z.enum(["secret", "text", "select", "boolean", "number"]),
  required: z.boolean(),
  label: z.string().min(1).max(128),
  help: z.string().min(1).max(512),
  allowed_values: uniqueStrings("allowed value").optional(),
}).superRefine((value, context) => {
  if (value.input_kind === "select" && value.allowed_values === undefined) {
    context.addIssue({code: "custom", message: "select credential field requires allowed_values"})
  }
  if (value.input_kind !== "select" && value.allowed_values !== undefined) {
    context.addIssue({code: "custom", message: "allowed_values is valid only for select credential fields"})
  }
})

export const CredentialSchemaDescriptorSchema = z.strictObject({
  schema_id: StableIdSchema,
  version: z.number().int().positive(),
  fields: z.array(CredentialFieldSchema).min(1).superRefine((fields, context) =>
    addDuplicateIssue(fields.map((field) => field.field_id), context, "credential field id"),
  ),
  provenance: ProvenanceSchema,
})

export const ProviderDescriptorSchema = z.strictObject({
  provider_id: StableIdSchema,
  display_name: z.string().min(1).max(128),
  documentation_url: HttpUrlSchema.optional(),
  declared_environment_names: z
    .array(z.string().min(1).max(128))
    .superRefine((values, context) => addDuplicateIssue(values, context, "declared environment name")),
  capabilities: z
    .array(CapabilitySchema)
    .min(1)
    .superRefine((values, context) => addDuplicateIssue(values, context, "provider capability")),
  connection_kinds: z
    .array(ConnectionKindSchema)
    .min(1)
    .superRefine((values, context) => addDuplicateIssue(values, context, "connection kind")),
  auth_methods: z.array(AuthMethodDescriptorSchema).superRefine((methods, context) =>
    addDuplicateIssue(methods.map((method) => method.auth_method_id), context, "auth method id"),
  ),
  provenance: ProvenanceSchema,
})

export const TypedSettingSchema = z.strictObject({
  setting_id: StableIdSchema,
  kind: z.enum(["string", "number", "boolean", "enum"]),
  required: z.boolean(),
  label: z.string().min(1).max(128),
  help: z.string().min(1).max(512),
  allowed_values: uniqueStrings("setting allowed value").optional(),
  minimum: z.number().finite().optional(),
  maximum: z.number().finite().optional(),
  default_value: z.union([z.string().max(4096), z.number().finite(), z.boolean()]).optional(),
}).superRefine((value, context) => {
  if (value.minimum !== undefined && value.maximum !== undefined && value.minimum > value.maximum) {
    context.addIssue({code: "custom", message: "setting minimum exceeds maximum"})
  }
  if (value.kind === "enum" && value.allowed_values === undefined) {
    context.addIssue({code: "custom", message: "enum setting requires allowed_values"})
  }
  if (value.kind !== "enum" && value.allowed_values !== undefined) {
    context.addIssue({code: "custom", message: "allowed_values is valid only for enum settings"})
  }
  if (value.kind !== "number" && (value.minimum !== undefined || value.maximum !== undefined)) {
    context.addIssue({code: "custom", message: "numeric bounds are valid only for number settings"})
  }
  if (value.default_value !== undefined) {
    if ((value.kind === "string" || value.kind === "enum") && typeof value.default_value !== "string") {
      context.addIssue({code: "custom", message: "string and enum setting defaults must be strings"})
    }
    if (value.kind === "boolean" && typeof value.default_value !== "boolean") {
      context.addIssue({code: "custom", message: "boolean setting default must be boolean"})
    }
    if (value.kind === "number" && typeof value.default_value !== "number") {
      context.addIssue({code: "custom", message: "number setting default must be numeric"})
    }
    if (
      value.kind === "enum" &&
      typeof value.default_value === "string" &&
      value.allowed_values !== undefined &&
      !value.allowed_values.includes(value.default_value)
    ) {
      context.addIssue({code: "custom", message: "enum setting default must be an allowed value"})
    }
    if (
      value.kind === "number" &&
      typeof value.default_value === "number" &&
      ((value.minimum !== undefined && value.default_value < value.minimum) ||
        (value.maximum !== undefined && value.default_value > value.maximum))
    ) {
      context.addIssue({code: "custom", message: "number setting default is outside its bounds"})
    }
  }
})

const ModalitiesSchema = z.strictObject({
  input: uniqueStrings("input modality"),
  output: uniqueStrings("output modality"),
})

const LlmLimitsSchema = z.strictObject({
  context_tokens: z.number().int().positive(),
  input_tokens: z.number().int().positive().optional(),
  output_tokens: z.number().int().positive(),
})

const LlmCostRateShape = {
  input_per_million: z.number().finite().nonnegative(),
  output_per_million: z.number().finite().nonnegative(),
  reasoning_per_million: z.number().finite().nonnegative().optional(),
  cache_read_per_million: z.number().finite().nonnegative().optional(),
  cache_write_per_million: z.number().finite().nonnegative().optional(),
  input_audio_per_million: z.number().finite().nonnegative().optional(),
  output_audio_per_million: z.number().finite().nonnegative().optional(),
}

const LlmCostsSchema = z.strictObject({
  currency: z.literal("USD"),
  ...LlmCostRateShape,
  context_over_200k: z.strictObject(LlmCostRateShape).optional(),
  tiers: z.array(z.strictObject({
    context_tokens: z.number().int().nonnegative(),
    ...LlmCostRateShape,
  })).optional(),
})

const LlmCapabilitiesSchema = z.strictObject({
  tools: z.boolean(),
  vision: z.boolean(),
  reasoning: z.boolean(),
  structured_output: z.boolean(),
  attachments: z.boolean(),
  temperature: z.boolean(),
})

const ModelVariantBaseShape = {
  variant_id: StableIdSchema,
  label: z.string().min(1).max(128),
}
const ModelVariantKindSchema = z.enum(["reasoning_effort", "reasoning_toggle", "reasoning_budget"])

const ModelVariantSchema = z.discriminatedUnion("kind", [
  z.strictObject({
    ...ModelVariantBaseShape,
    kind: z.literal("reasoning_effort"),
    effort: z.enum(["none", "minimal", "low", "medium", "high", "xhigh", "max", "default"]),
  }),
  z.strictObject({
    ...ModelVariantBaseShape,
    kind: z.literal("reasoning_toggle"),
    enabled: z.boolean(),
  }),
  z.strictObject({
    ...ModelVariantBaseShape,
    kind: z.literal("reasoning_budget"),
    minimum_tokens: z.number().int().min(-1).optional(),
    maximum_tokens: z.number().int().nonnegative().optional(),
  }).superRefine((value, context) => {
    if (
      value.minimum_tokens !== undefined &&
      value.minimum_tokens >= 0 &&
      value.maximum_tokens !== undefined &&
      value.minimum_tokens > value.maximum_tokens
    ) {
      context.addIssue({code: "custom", message: "reasoning budget minimum exceeds maximum"})
    }
  }),
])

export const LlmModelDescriptorSchema = z.strictObject({
  capability: z.literal("llm"),
  provider_id: StableIdSchema,
  model_id: ModelIdSchema,
  display_name: z.string().min(1).max(256),
  description: z.string().min(1).max(8192),
  family: z.string().min(1).max(128),
  knowledge_cutoff: CatalogDateSchema.optional(),
  release_date: CatalogDateSchema,
  last_updated: CatalogDateSchema,
  open_weights: z.boolean(),
  license: z.string().min(1).max(256).optional(),
  modalities: ModalitiesSchema,
  limits: LlmLimitsSchema,
  costs: LlmCostsSchema.optional(),
  capabilities: LlmCapabilitiesSchema,
  status: StatusSchema,
  variants: z.array(ModelVariantSchema).superRefine((variants, context) =>
    addDuplicateIssue(variants.map((variant) => variant.variant_id), context, "model variant id"),
  ),
  provenance: ProvenanceSchema,
}).superRefine((value, context) => {
  if (!value.capabilities.reasoning && value.variants.length > 0) {
    context.addIssue({code: "custom", message: "non-reasoning model cannot declare reasoning variants"})
  }
})

export const SttModelDescriptorSchema = z.strictObject({
  capability: z.literal("stt"),
  provider_id: StableIdSchema,
  service_id: StableIdSchema,
  model_id: ModelIdSchema,
  realtime: z.boolean(),
  interim_results: z.boolean(),
  languages: uniqueStrings("STT language"),
  audio_inputs: uniqueStrings("STT audio input"),
  typed_settings: z.array(TypedSettingSchema).superRefine((settings, context) =>
    addDuplicateIssue(settings.map((setting) => setting.setting_id), context, "setting id"),
  ),
  provenance: ProvenanceSchema,
})

export const TtsServiceDescriptorSchema = z.strictObject({
  capability: z.literal("tts"),
  provider_id: StableIdSchema,
  service_id: StableIdSchema,
  tier: z.enum(["hosted", "local", "community"]),
  streaming: z.boolean(),
  interruption: z.boolean(),
  audio_outputs: uniqueStrings("TTS audio output"),
  model_ids: uniqueModelIds("TTS model id"),
  voice_ids: uniqueStableIds("TTS voice id"),
  typed_settings: z.array(TypedSettingSchema).superRefine((settings, context) =>
    addDuplicateIssue(settings.map((setting) => setting.setting_id), context, "setting id"),
  ),
  provenance: ProvenanceSchema,
})

export const TtsVoiceDescriptorSchema = z.strictObject({
  capability: z.literal("tts"),
  provider_id: StableIdSchema,
  service_id: StableIdSchema,
  voice_id: StableIdSchema,
  model_ids: uniqueModelIds("voice model id"),
  languages: uniqueStrings("voice language"),
  traits: uniqueStrings("voice trait"),
  status: StatusSchema,
  provenance: ProvenanceSchema,
})

export const CatalogTargetRefSchema = z.discriminatedUnion("capability", [
  z.strictObject({
    capability: z.literal("llm"),
    provider_id: StableIdSchema,
    model_id: ModelIdSchema,
    variant_id: StableIdSchema.optional(),
  }),
  z.strictObject({
    capability: z.literal("stt"),
    provider_id: StableIdSchema,
    service_id: StableIdSchema,
    model_id: ModelIdSchema,
  }),
  z.strictObject({
    capability: z.literal("tts"),
    provider_id: StableIdSchema,
    service_id: StableIdSchema,
    model_id: ModelIdSchema,
    voice_id: StableIdSchema,
  }),
])

const AdapterBaseShape = {
  adapter_id: StableIdSchema,
  provider_ids: uniqueStableIds("adapter provider id"),
  model_ids: uniqueModelIds("adapter model id"),
  connection_kinds: z
    .array(ConnectionKindSchema)
    .min(1)
    .superRefine((values, context) => addDuplicateIssue(values, context, "adapter connection kind")),
  auth_method_ids: uniqueStableIds("adapter auth method id"),
  streaming: z.boolean(),
  cancellation: z.boolean(),
  session_affinity: z.boolean(),
  dependency_revision: RevisionSchema,
  runtime_revision: RevisionSchema,
  runtime_artifact_sha256: HashSchema,
}

export const LlmAdapterDescriptorSchema = z.strictObject({
  ...AdapterBaseShape,
  capability: z.literal("llm"),
  endpoint_profile_ids: uniqueStableIdsAllowEmpty("adapter endpoint profile id"),
  runtime_profile_ids: uniqueStableIdsAllowEmpty("adapter runtime profile id"),
  redirect_policy: z.enum(["forbid", "same_origin"]),
  input_modalities: uniqueStrings("adapter input modality"),
  output_modalities: uniqueStrings("adapter output modality"),
  tools: z.boolean(),
  reasoning: z.boolean(),
  structured_output: z.boolean(),
  variant_kinds: z.array(ModelVariantKindSchema).superRefine((values, context) =>
    addDuplicateIssue(values, context, "adapter variant kind"),
  ),
  protocol_version: RevisionSchema,
  event_version: RevisionSchema,
}).superRefine((value, context) => {
  const hasEndpointKind = value.connection_kinds.some((kind) => kind === "api_key" || kind === "gateway")
  const hasRuntimeKind = value.connection_kinds.some(
    (kind) => kind === "subscription_runtime" || kind === "local_runtime",
  )
  if (hasEndpointKind && value.endpoint_profile_ids.length === 0) {
    context.addIssue({code: "custom", path: ["endpoint_profile_ids"], message: "endpoint adapter requires a profile"})
  }
  if (!hasEndpointKind && value.endpoint_profile_ids.length !== 0) {
    context.addIssue({code: "custom", path: ["endpoint_profile_ids"], message: "runtime adapter cannot declare endpoint profiles"})
  }
  if (hasRuntimeKind && value.runtime_profile_ids.length === 0) {
    context.addIssue({code: "custom", path: ["runtime_profile_ids"], message: "runtime adapter requires a profile"})
  }
  if (!hasRuntimeKind && value.runtime_profile_ids.length !== 0) {
    context.addIssue({code: "custom", path: ["runtime_profile_ids"], message: "endpoint adapter cannot declare runtime profiles"})
  }
  if (hasEndpointKind && hasRuntimeKind) {
    context.addIssue({code: "custom", message: "LLM adapter cannot mix endpoint and runtime profile authority"})
  }
})

export const SttAdapterDescriptorSchema = z.strictObject({
  ...AdapterBaseShape,
  capability: z.literal("stt"),
  service_ids: uniqueStableIds("adapter service id"),
})

export const TtsAdapterDescriptorSchema = z.strictObject({
  ...AdapterBaseShape,
  capability: z.literal("tts"),
  service_ids: uniqueStableIds("adapter service id"),
  voice_ids: uniqueStableIds("adapter voice id"),
})

export const RuntimeAdapterDescriptorSchema = z.discriminatedUnion("capability", [
  LlmAdapterDescriptorSchema,
  SttAdapterDescriptorSchema,
  TtsAdapterDescriptorSchema,
])

const ArtifactHeaderShape = {
  schema_version: z.literal(PROVIDER_CATALOG_SCHEMA_VERSION),
  schema_hash: HashSchema,
  source_revision: RevisionSchema,
}

export const LlmCatalogArtifactSchema = z.strictObject({
  ...ArtifactHeaderShape,
  providers: z.array(ProviderDescriptorSchema),
  credential_schemas: z.array(CredentialSchemaDescriptorSchema),
  llm_models: z.array(LlmModelDescriptorSchema),
})

export const VoiceServicesArtifactSchema = z.strictObject({
  ...ArtifactHeaderShape,
  providers: z.array(ProviderDescriptorSchema),
  credential_schemas: z.array(CredentialSchemaDescriptorSchema),
  stt_models: z.array(SttModelDescriptorSchema),
  tts_services: z.array(TtsServiceDescriptorSchema),
  tts_voices: z.array(TtsVoiceDescriptorSchema),
})

export const LlmRuntimeManifestSchema = z.strictObject({
  ...ArtifactHeaderShape,
  adapters: z.array(LlmAdapterDescriptorSchema).min(1),
})

export const VoiceRuntimeManifestSchema = z.strictObject({
  ...ArtifactHeaderShape,
  adapters: z.array(z.discriminatedUnion("capability", [SttAdapterDescriptorSchema, TtsAdapterDescriptorSchema])).min(1),
})

export const CatalogArtifactSchema = z.union([
  LlmCatalogArtifactSchema,
  VoiceServicesArtifactSchema,
  LlmRuntimeManifestSchema,
  VoiceRuntimeManifestSchema,
])

export type ProviderDescriptor = z.infer<typeof ProviderDescriptorSchema>
export type CredentialSchemaDescriptor = z.infer<typeof CredentialSchemaDescriptorSchema>
export type LlmModelDescriptor = z.infer<typeof LlmModelDescriptorSchema>
export type SttModelDescriptor = z.infer<typeof SttModelDescriptorSchema>
export type TtsServiceDescriptor = z.infer<typeof TtsServiceDescriptorSchema>
export type TtsVoiceDescriptor = z.infer<typeof TtsVoiceDescriptorSchema>
export type CatalogTargetRef = z.infer<typeof CatalogTargetRefSchema>
export type RuntimeAdapterDescriptor = z.infer<typeof RuntimeAdapterDescriptorSchema>
export type LlmCatalogArtifact = z.infer<typeof LlmCatalogArtifactSchema>
export type VoiceServicesArtifact = z.infer<typeof VoiceServicesArtifactSchema>
export type LlmRuntimeManifest = z.infer<typeof LlmRuntimeManifestSchema>
export type VoiceRuntimeManifest = z.infer<typeof VoiceRuntimeManifestSchema>
export type CatalogArtifact = z.infer<typeof CatalogArtifactSchema>
