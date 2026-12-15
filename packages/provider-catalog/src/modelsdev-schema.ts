import {parse as parseToml} from "toml"
import {z} from "zod"

const DateSchema = z.string().regex(/^\d{4}-\d{2}(?:-\d{2})?$/u)
const ModalitySchema = z.enum(["text", "audio", "image", "video", "pdf"])
const JsonValueSchema: z.ZodType<unknown> = z.lazy(() =>
  z.union([
    z.string(),
    z.number(),
    z.boolean(),
    z.null(),
    z.array(JsonValueSchema),
    z.record(z.string(), JsonValueSchema),
  ]),
)

const ProvenanceLinkSchema = z.strictObject({
  label: z.string().min(1).optional(),
  url: z.string().min(1),
  type: z.string().min(1).optional(),
})

const WeightSchema = z.strictObject({
  label: z.string().min(1).optional(),
  url: z.string().min(1),
  format: z.string().min(1).optional(),
  quantization: z.string().min(1).optional(),
})

const BenchmarkSchema = z.strictObject({
  name: z.string().min(1),
  score: z.union([z.number(), z.string().min(1)]),
  metric: z.string().min(1).optional(),
  harness: z.string().min(1).optional(),
  variant: z.string().min(1).optional(),
  dataset: z.string().min(1).optional(),
  version: z.string().min(1).optional(),
  source: z.string().min(1).optional(),
  date: DateSchema.optional(),
})

const ModalitiesSchema = z.strictObject({
  input: z.array(ModalitySchema),
  output: z.array(ModalitySchema),
})

const SourceModalitiesSchema = z.strictObject({
  input: z.array(ModalitySchema).optional(),
  output: z.array(ModalitySchema).optional(),
}).refine((value) => value.input !== undefined || value.output !== undefined, {
  message: "a source modalities override must declare input or output",
})

const ModelLimitSchema = z.strictObject({
  context: z.number().int().nonnegative(),
  input: z.number().int().nonnegative().optional(),
  output: z.number().int().nonnegative().optional(),
})

const SourceModelLimitSchema = z.strictObject({
  context: z.number().int().nonnegative().optional(),
  input: z.number().int().nonnegative().optional(),
  output: z.number().int().nonnegative().optional(),
}).refine(
  (value) => value.context !== undefined || value.input !== undefined || value.output !== undefined,
  {message: "a source limit override must declare at least one limit"},
)

const CostCoreShape = {
  input: z.number().nonnegative(),
  output: z.number().nonnegative(),
  reasoning: z.number().nonnegative().optional(),
  cache_read: z.number().nonnegative().optional(),
  cache_write: z.number().nonnegative().optional(),
  input_audio: z.number().nonnegative().optional(),
  output_audio: z.number().nonnegative().optional(),
}

const CostTierSchema = z.strictObject({
  ...CostCoreShape,
  tier: z.strictObject({type: z.literal("context").optional(), size: z.number().int().nonnegative()}),
})

const CostSchema = z.strictObject({
  ...CostCoreShape,
  context_over_200k: z.strictObject(CostCoreShape).optional(),
  tiers: z.array(CostTierSchema).optional(),
})

const ReasoningOptionSchema = z.discriminatedUnion("type", [
  z.strictObject({type: z.literal("toggle")}),
  z.strictObject({
    type: z.literal("effort"),
    values: z.array(
      z.preprocess(
        (value) => value === "null" ? null : value,
        z.union([
          z.null(),
          z.enum(["none", "minimal", "low", "medium", "high", "xhigh", "max", "default"]),
        ]),
      ),
    ),
  }),
  z.strictObject({
    type: z.literal("budget_tokens"),
    min: z.number().min(-1).optional(),
    max: z.number().nonnegative().optional(),
  }),
]).superRefine((value, context) => {
  if (
    value.type === "budget_tokens" &&
    value.min !== undefined &&
    value.max !== undefined &&
    value.min > value.max
  ) {
    context.addIssue({code: "custom", message: "reasoning budget minimum exceeds maximum"})
  }
})

const ModelSourceShape = {
  name: z.string().min(1).optional(),
  description: z.string().min(1).optional(),
  family: z.string().min(1).optional(),
  attachment: z.boolean().optional(),
  reasoning: z.boolean().optional(),
  reasoning_options: z.array(ReasoningOptionSchema).optional(),
  tool_call: z.boolean().optional(),
  interleaved: z.union([
    z.literal(true),
    z.strictObject({field: z.enum(["reasoning_content", "reasoning_details"])}),
  ]).optional(),
  structured_output: z.boolean().optional(),
  temperature: z.boolean().optional(),
  knowledge: DateSchema.optional(),
  release_date: DateSchema.optional(),
  last_updated: DateSchema.optional(),
  modalities: SourceModalitiesSchema.optional(),
  open_weights: z.boolean().optional(),
  limit: SourceModelLimitSchema.optional(),
  license: z.string().min(1).optional(),
  links: z.array(ProvenanceLinkSchema).optional(),
  weights: z.array(WeightSchema).optional(),
  benchmarks: z.array(BenchmarkSchema).optional(),
  status: z.enum(["alpha", "beta", "deprecated"]).optional(),
  experimental: z.strictObject({
    modes: z.record(z.string(), z.strictObject({
      cost: CostSchema.optional(),
      provider: z.strictObject({
        body: z.record(z.string(), JsonValueSchema).optional(),
        headers: z.record(z.string(), z.string()).optional(),
      }).optional(),
    })).optional(),
  }).optional(),
  provider: z.strictObject({
    npm: z.string().optional(),
    api: z.string().optional(),
    shape: z.enum(["responses", "completions"]).optional(),
    body: z.record(z.string(), JsonValueSchema).optional(),
    headers: z.record(z.string(), z.string()).optional(),
  }).optional(),
  cost: CostSchema.optional(),
}

export const ModelsDevProviderSchema = z.strictObject({
  name: z.string().min(1),
  env: z.array(z.string().min(1)).min(1),
  npm: z.string().min(1),
  api: z.string().min(1).optional(),
  doc: z.string().min(1),
})

export const ModelsDevBaseModelSchema = z.strictObject(ModelSourceShape)

export const ModelsDevProviderModelSchema = z.strictObject({
  base_model: z.string().min(1).optional(),
  base_model_omit: z.array(z.string().min(1)).optional(),
  ...ModelSourceShape,
})

export const ResolvedModelsDevModelSchema = z.strictObject({
  ...ModelSourceShape,
  name: z.string().min(1),
  description: z.string().min(1),
  attachment: z.boolean(),
  reasoning: z.boolean(),
  tool_call: z.boolean(),
  release_date: DateSchema,
  last_updated: DateSchema,
  modalities: ModalitiesSchema,
  open_weights: z.boolean(),
  limit: z.strictObject({
    context: z.number().int().nonnegative(),
    input: z.number().int().nonnegative().optional(),
    output: z.number().int().nonnegative(),
  }),
})

export type ModelsDevProvider = z.infer<typeof ModelsDevProviderSchema>
export type ModelsDevBaseModel = z.infer<typeof ModelsDevBaseModelSchema>
export type ModelsDevProviderModel = z.infer<typeof ModelsDevProviderModelSchema>
export type ResolvedModelsDevModel = z.infer<typeof ResolvedModelsDevModelSchema>

export function parseModelsDevToml(text: string): Record<string, unknown> {
  const parsed = parseToml(text) as unknown
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Models.dev TOML root must be an object")
  }
  return parsed as Record<string, unknown>
}

export function parseModelsDevProvider(value: unknown): ModelsDevProvider {
  return ModelsDevProviderSchema.parse(value)
}

export function parseModelsDevBaseModel(value: unknown): ModelsDevBaseModel {
  return ModelsDevBaseModelSchema.parse(value)
}

export function parseModelsDevProviderModel(value: unknown): ModelsDevProviderModel {
  return ModelsDevProviderModelSchema.parse(value)
}

export function parseResolvedModelsDevModel(value: unknown): ResolvedModelsDevModel {
  return ResolvedModelsDevModelSchema.parse(value)
}
