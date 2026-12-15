import { pathToFileURL } from "node:url"

import { Effect, Layer, Stream } from "effect"
import { FetchHttpClient } from "effect/unstable/http"

import * as LLM from "./adopted/opencode/llm/llm"
import { LLMClient } from "./adopted/opencode/llm/route/client"
import { RequestExecutor } from "./adopted/opencode/llm/route/executor"
import type { Message } from "./adopted/opencode/llm/schema/messages"
import { PdoEventAdapter, type PdoProviderEvent } from "./pdo-events"
import {
  assertPublicEndpointResolution,
  buildModel,
  PROVIDER_INVOCATION_VERSION,
  resolveEndpointProfile,
  runtimeAdapterDescriptors,
} from "./static-registry"

declare const __PDO_PROVIDER_RUNTIME_ENTRY__: boolean

const MAX_INPUT_LINE_BYTES = 1_048_576
const MAX_MESSAGES = 512
const MAX_MESSAGE_CHARS = 256_000
const MAX_INVOCATION_CHARS = 256
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/u

type ReasoningVariant =
  | { readonly kind: "reasoning_effort"; readonly effort: "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" }
  | { readonly kind: "reasoning_budget"; readonly budget_tokens: number }
  | { readonly kind: "reasoning_toggle"; readonly enabled: boolean }

export interface CredentialBootstrapFrame {
  readonly schema_version: typeof PROVIDER_INVOCATION_VERSION
  readonly type: "credential_bootstrap"
  readonly invocation_public_id: string
  readonly adapter_id: string
  readonly provider_id: string
  readonly model_id: string
  readonly endpoint_profile_id: string
  readonly api_key: string
}

export interface InvocationRequestFrame {
  readonly schema_version: typeof PROVIDER_INVOCATION_VERSION
  readonly type: "invoke"
  readonly invocation_public_id: string
  readonly messages: readonly { readonly role: "system" | "user" | "assistant"; readonly content: string }[]
  readonly max_output_tokens: number
  readonly temperature?: number
  readonly variant?: ReasoningVariant
}

export interface CancelFrame {
  readonly schema_version: typeof PROVIDER_INVOCATION_VERSION
  readonly type: "cancel"
  readonly invocation_public_id: string
  readonly reason: "operator" | "disconnect" | "timeout" | "shutdown" | "unsupported_harness_capability"
}

type InputFrame = CredentialBootstrapFrame | InvocationRequestFrame | CancelFrame

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)

const exactKeys = (value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []): void => {
  const allowed = new Set([...required, ...optional])
  if (required.some((key) => !(key in value)) || Object.keys(value).some((key) => !allowed.has(key))) {
    throw new Error("provider.protocol.invalid_fields")
  }
}

const stringField = (value: Record<string, unknown>, key: string, maximum: number): string => {
  const field = value[key]
  if (typeof field !== "string" || field.length === 0 || field.length > maximum) {
    throw new Error("provider.protocol.invalid_field")
  }
  return field
}

const invocationId = (value: Record<string, unknown>): string => {
  const id = stringField(value, "invocation_public_id", MAX_INVOCATION_CHARS)
  if (!ID.test(id)) throw new Error("provider.protocol.invalid_invocation")
  return id
}

const commonFrame = (value: Record<string, unknown>): void => {
  if (value.schema_version !== PROVIDER_INVOCATION_VERSION) throw new Error("provider.protocol.unsupported_version")
}

const parseBootstrap = (value: Record<string, unknown>): CredentialBootstrapFrame => {
  exactKeys(value, [
    "schema_version", "type", "invocation_public_id", "adapter_id", "provider_id", "model_id",
    "endpoint_profile_id", "api_key",
  ])
  commonFrame(value)
  if (value.type !== "credential_bootstrap") throw new Error("provider.protocol.invalid_type")
  return {
    schema_version: PROVIDER_INVOCATION_VERSION,
    type: "credential_bootstrap",
    invocation_public_id: invocationId(value),
    adapter_id: stringField(value, "adapter_id", 128),
    provider_id: stringField(value, "provider_id", 128),
    model_id: stringField(value, "model_id", 256),
    endpoint_profile_id: stringField(value, "endpoint_profile_id", 128),
    api_key: stringField(value, "api_key", 16_384),
  }
}

const parseVariant = (value: unknown): ReasoningVariant | undefined => {
  if (value === undefined) return undefined
  if (!isRecord(value) || typeof value.kind !== "string") throw new Error("provider.protocol.invalid_variant")
  if (value.kind === "reasoning_effort") {
    exactKeys(value, ["kind", "effort"])
    const efforts = new Set(["none", "minimal", "low", "medium", "high", "xhigh", "max"])
    if (typeof value.effort !== "string" || !efforts.has(value.effort)) throw new Error("provider.protocol.invalid_variant")
    return {
      kind: "reasoning_effort",
      effort: value.effort as Extract<ReasoningVariant, { kind: "reasoning_effort" }>["effort"],
    }
  }
  if (value.kind === "reasoning_budget") {
    exactKeys(value, ["kind", "budget_tokens"])
    if (!Number.isSafeInteger(value.budget_tokens) || Number(value.budget_tokens) < 1 || Number(value.budget_tokens) > 131_072) {
      throw new Error("provider.protocol.invalid_variant")
    }
    return { kind: "reasoning_budget", budget_tokens: Number(value.budget_tokens) }
  }
  if (value.kind === "reasoning_toggle") {
    exactKeys(value, ["kind", "enabled"])
    if (typeof value.enabled !== "boolean") throw new Error("provider.protocol.invalid_variant")
    return { kind: "reasoning_toggle", enabled: value.enabled }
  }
  throw new Error("provider.protocol.invalid_variant")
}

const parseInvoke = (value: Record<string, unknown>): InvocationRequestFrame => {
  exactKeys(value, ["schema_version", "type", "invocation_public_id", "messages", "max_output_tokens"], [
    "temperature", "variant",
  ])
  commonFrame(value)
  if (value.type !== "invoke" || !Array.isArray(value.messages) || value.messages.length === 0 ||
      value.messages.length > MAX_MESSAGES) throw new Error("provider.protocol.invalid_request")
  const messages: Array<InvocationRequestFrame["messages"][number]> = value.messages.map((message) => {
    if (!isRecord(message)) throw new Error("provider.protocol.invalid_message")
    exactKeys(message, ["role", "content"])
    if (message.role !== "system" && message.role !== "user" && message.role !== "assistant") {
      throw new Error("provider.protocol.invalid_message")
    }
    const content = stringField(message, "content", MAX_MESSAGE_CHARS)
    return { role: message.role, content }
  })
  if (!Number.isSafeInteger(value.max_output_tokens) || Number(value.max_output_tokens) < 1 ||
      Number(value.max_output_tokens) > 131_072) throw new Error("provider.protocol.invalid_request")
  if (value.temperature !== undefined &&
      (typeof value.temperature !== "number" || !Number.isFinite(value.temperature) || value.temperature < 0 || value.temperature > 2)) {
    throw new Error("provider.protocol.invalid_request")
  }
  return {
    schema_version: PROVIDER_INVOCATION_VERSION,
    type: "invoke",
    invocation_public_id: invocationId(value),
    messages,
    max_output_tokens: Number(value.max_output_tokens),
    ...(value.temperature === undefined ? {} : { temperature: value.temperature as number }),
    ...(value.variant === undefined ? {} : { variant: parseVariant(value.variant)! }),
  }
}

const parseCancel = (value: Record<string, unknown>): CancelFrame => {
  exactKeys(value, ["schema_version", "type", "invocation_public_id", "reason"])
  commonFrame(value)
  if (value.type !== "cancel" || ![
    "operator", "disconnect", "timeout", "shutdown", "unsupported_harness_capability",
  ].includes(String(value.reason))) {
    throw new Error("provider.protocol.invalid_cancel")
  }
  return {
    schema_version: PROVIDER_INVOCATION_VERSION,
    type: "cancel",
    invocation_public_id: invocationId(value),
    reason: value.reason as CancelFrame["reason"],
  }
}

export const parseInputFrame = (line: string): InputFrame => {
  if (Buffer.byteLength(line, "utf8") > MAX_INPUT_LINE_BYTES) throw new Error("provider.protocol.oversized_frame")
  let value: unknown
  try {
    value = JSON.parse(line)
  } catch {
    throw new Error("provider.protocol.invalid_json")
  }
  if (!isRecord(value)) throw new Error("provider.protocol.invalid_frame")
  if (value.type === "credential_bootstrap") return parseBootstrap(value)
  if (value.type === "invoke") return parseInvoke(value)
  if (value.type === "cancel") return parseCancel(value)
  throw new Error("provider.protocol.invalid_type")
}

const providerOptions = (profileKind: string, variant: ReasoningVariant | undefined): Record<string, Record<string, unknown>> | undefined => {
  if (!variant) return undefined
  if (variant.kind === "reasoning_effort") return { openai: { reasoningEffort: variant.effort } }
  if (variant.kind === "reasoning_budget" && profileKind === "anthropic") {
    return { anthropic: { thinking: { type: "enabled", budgetTokens: variant.budget_tokens } } }
  }
  if (variant.kind === "reasoning_budget" && profileKind === "google") {
    return { gemini: { thinkingConfig: { thinkingBudget: variant.budget_tokens } } }
  }
  throw new Error("provider.runtime_variant_unsupported")
}

const toMessages = (messages: InvocationRequestFrame["messages"]): readonly Message.Input[] =>
  messages.map((message) => ({ role: message.role, content: message.content }))

export interface InvocationSink {
  readonly write: (event: PdoProviderEvent) => void
}

export const executeInvocation = async (
  bootstrap: CredentialBootstrapFrame,
  request: InvocationRequestFrame,
  signal: AbortSignal,
  sink: InvocationSink,
): Promise<void> => {
  if (bootstrap.invocation_public_id !== request.invocation_public_id) {
    throw new Error("provider.protocol.invocation_mismatch")
  }
  const profile = resolveEndpointProfile(bootstrap.endpoint_profile_id)
  if (profile.endpointProfileId !== "pdo.test.openai-compatible") await assertPublicEndpointResolution(profile)
  if (request.variant && !profile.variantKinds.includes(request.variant.kind)) {
    throw new Error("provider.runtime_variant_unsupported")
  }
  const model = buildModel({
    adapterId: bootstrap.adapter_id,
    providerId: bootstrap.provider_id,
    modelId: bootstrap.model_id,
    endpointProfileId: bootstrap.endpoint_profile_id,
    apiKey: bootstrap.api_key,
  })
  const adapter = new PdoEventAdapter(request.invocation_public_id)
  sink.write(adapter.ready())
  const llmRequest = LLM.request({
    id: request.invocation_public_id,
    model,
    messages: toMessages(request.messages),
    generation: {
      maxTokens: request.max_output_tokens,
      ...(request.temperature === undefined ? {} : { temperature: request.temperature }),
    },
    providerOptions: providerOptions(profile.adapterKind, request.variant),
    tools: [],
    toolChoice: "none",
  })
  const runtimeLayer = LLMClient.layer.pipe(Layer.provide(RequestExecutor.fetchLayer))
  const run = LLM.stream(llmRequest).pipe(
    Stream.runForEach((event) => Effect.sync(() => adapter.adapt(event).forEach(sink.write))),
    Effect.provide(runtimeLayer),
    Effect.provideService(FetchHttpClient.RequestInit, {
      redirect: "manual",
      credentials: "omit",
      cache: "no-store",
    }),
  )
  try {
    await Effect.runPromise(run, { signal })
    if (!adapter.terminal) sink.write(adapter.failure(new Error("provider.protocol.terminal_required")))
  } catch (error) {
    if (!adapter.terminal) sink.write(signal.aborted ? adapter.cancelled() : adapter.failure(error))
  }
}

const safeInvocationFromLine = (line: string): string => {
  try {
    const value = JSON.parse(line) as unknown
    if (isRecord(value) && typeof value.invocation_public_id === "string" && ID.test(value.invocation_public_id)) {
      return value.invocation_public_id
    }
  } catch {
    // The protocol violation below is deliberately content-free.
  }
  return "invalid"
}

const protocolViolation = (invocationPublicId: string, code: string, sequence = 0): PdoProviderEvent => ({
  schema_version: "pdo.provider-event.v1",
  invocation_public_id: invocationPublicId,
  sequence,
  type: "protocol_violation",
  code,
})

export const runStdio = async (): Promise<number> => {
  let bootstrap: CredentialBootstrapFrame | undefined
  let active: Promise<void> | undefined
  let abort: AbortController | undefined
  let terminal = false
  let buffer = Buffer.alloc(0)
  let credentialForRedaction: string | undefined

  const write = (event: PdoProviderEvent): void => {
    if (terminal) return
    const text = JSON.stringify(event)
    if (credentialForRedaction && text.includes(credentialForRedaction)) {
      terminal = true
      process.stdout.write(`${JSON.stringify(protocolViolation(
        event.invocation_public_id,
        "provider.protocol.secret_output",
        event.sequence,
      ))}\n`)
      abort?.abort()
      return
    }
    process.stdout.write(`${text}\n`)
    terminal = event.type === "finish" || event.type === "safe_error" || event.type === "protocol_violation"
  }

  const fail = (invocationPublicId: string, code: string): void => {
    if (!terminal) write(protocolViolation(invocationPublicId, code))
    abort?.abort()
  }

  const handleLine = (line: string): void => {
    if (terminal || line.length === 0) return
    let frame: InputFrame
    try {
      frame = parseInputFrame(line)
    } catch (error) {
      fail(safeInvocationFromLine(line), error instanceof Error ? error.message : "provider.protocol.invalid_frame")
      return
    }
    if (frame.type === "credential_bootstrap") {
      if (bootstrap || active) return fail(frame.invocation_public_id, "provider.protocol.invalid_order")
      bootstrap = frame
      credentialForRedaction = frame.api_key
      return
    }
    if (frame.type === "invoke") {
      if (!bootstrap || active || bootstrap.invocation_public_id !== frame.invocation_public_id) {
        return fail(frame.invocation_public_id, "provider.protocol.invalid_order")
      }
      abort = new AbortController()
      active = executeInvocation(bootstrap, frame, abort.signal, { write }).finally(() => {
        bootstrap = undefined
        credentialForRedaction = undefined
      })
      return
    }
    if (!active || !abort || !bootstrap || bootstrap.invocation_public_id !== frame.invocation_public_id || abort.signal.aborted) {
      return fail(frame.invocation_public_id, "provider.protocol.invalid_order")
    }
    abort.abort(frame.reason)
  }

  for await (const chunk of process.stdin) {
    buffer = Buffer.concat([buffer, Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)])
    if (buffer.length > MAX_INPUT_LINE_BYTES && !buffer.includes(0x0a)) {
      fail("invalid", "provider.protocol.oversized_frame")
      break
    }
    let newline = buffer.indexOf(0x0a)
    while (newline >= 0) {
      const lineBuffer = buffer.subarray(0, newline)
      buffer = buffer.subarray(newline + 1)
      if (lineBuffer.length > MAX_INPUT_LINE_BYTES) {
        fail("invalid", "provider.protocol.oversized_frame")
        break
      }
      handleLine(lineBuffer.toString("utf8").replace(/\r$/u, ""))
      newline = buffer.indexOf(0x0a)
    }
    if (terminal) break
  }
  if (!terminal && buffer.length > 0) handleLine(buffer.toString("utf8").replace(/\r$/u, ""))
  if (!active && !terminal) fail(bootstrap?.invocation_public_id ?? "invalid", "provider.protocol.request_required")
  await active
  return terminal ? 0 : 1
}

export { runtimeAdapterDescriptors }

const entry = process.argv[1]
if (__PDO_PROVIDER_RUNTIME_ENTRY__ && entry && pathToFileURL(entry).href === import.meta.url) {
  runStdio().then(
    (code) => { process.exitCode = code },
    () => { process.exitCode = 1 },
  )
}
