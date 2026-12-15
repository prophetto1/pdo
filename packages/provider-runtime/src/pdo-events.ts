import type { LLMError, LLMEvent, Usage } from "./adopted/opencode/llm/schema"
import { PROVIDER_EVENT_VERSION } from "./static-registry"

const MAX_DELTA_CHARS = 32_768
const MAX_TOOL_ARGUMENT_CHARS = 256_000
const MAX_STREAM_TEXT_CHARS = 2_000_000

interface EventBase {
  readonly schema_version: typeof PROVIDER_EVENT_VERSION
  readonly invocation_public_id: string
  readonly sequence: number
}

export type PdoProviderEvent =
  | (EventBase & { readonly type: "ready" })
  | (EventBase & { readonly type: "text_delta"; readonly text: string })
  | (EventBase & { readonly type: "reasoning_delta"; readonly text: string })
  | (EventBase & { readonly type: "tool_call_start"; readonly call_public_id: string; readonly tool_name: string })
  | (EventBase & { readonly type: "tool_call_delta"; readonly call_public_id: string; readonly arguments_delta: string })
  | (EventBase & { readonly type: "tool_call_end"; readonly call_public_id: string })
  | (EventBase & { readonly type: "tool_result"; readonly call_public_id: string; readonly tool_name: string })
  | (EventBase & { readonly type: "usage"; readonly input_tokens: number; readonly output_tokens: number })
  | (EventBase & { readonly type: "finish"; readonly reason: "completed" | "cancelled" | "length" })
  | (EventBase & { readonly type: "safe_error"; readonly code: string; readonly retryable: boolean })
  | (EventBase & { readonly type: "protocol_violation"; readonly code: string })

type PdoProviderEventInput = PdoProviderEvent extends infer Event
  ? Event extends EventBase
    ? Omit<Event, keyof EventBase>
    : never
  : never

const chunks = (value: string): string[] => {
  if (value.length === 0) return []
  const result: string[] = []
  for (let offset = 0; offset < value.length;) {
    let end = Math.min(offset + MAX_DELTA_CHARS, value.length)
    const lastCodeUnit = value.charCodeAt(end - 1)
    const nextCodeUnit = value.charCodeAt(end)
    if (
      end < value.length
      && lastCodeUnit >= 0xD800 && lastCodeUnit <= 0xDBFF
      && nextCodeUnit >= 0xDC00 && nextCodeUnit <= 0xDFFF
    ) {
      end -= 1
    }
    result.push(value.slice(offset, end))
    offset = end
  }
  return result
}

const usageEvent = (usage: Usage | undefined): { input_tokens: number; output_tokens: number } | undefined => {
  if (!usage) return undefined
  const input = usage.inputTokens
  const output = usage.outputTokens
  if (input === undefined || output === undefined || !Number.isFinite(input) || !Number.isFinite(output)) return undefined
  return { input_tokens: Math.max(0, Math.trunc(input)), output_tokens: Math.max(0, Math.trunc(output)) }
}

export const safeError = (error: unknown): { code: string; retryable: boolean } => {
  const candidate = error as Partial<LLMError> | undefined
  const reason = candidate && typeof candidate === "object" && "reason" in candidate
    ? candidate.reason as { _tag?: string; classification?: string }
    : undefined
  if (reason?.classification === "context-overflow") return { code: "provider.context_overflow", retryable: false }
  switch (reason?._tag) {
    case "Authentication": return { code: "provider.authentication", retryable: false }
    case "RateLimit": return { code: "provider.rate_limit", retryable: true }
    case "QuotaExceeded": return { code: "provider.quota_exceeded", retryable: false }
    case "ContentPolicy": return { code: "provider.content_policy", retryable: false }
    case "InvalidRequest": return { code: "provider.invalid_request", retryable: false }
    case "ProviderInternal": return { code: "provider.internal", retryable: true }
    case "Transport": return { code: "provider.transport", retryable: false }
    case "InvalidProviderOutput": return { code: "provider.invalid_output", retryable: false }
    default: return { code: "provider.failed", retryable: false }
  }
}

export class PdoEventAdapter {
  readonly #invocationPublicId: string
  #sequence = 0
  #ready = false
  #terminal = false
  #streamTextChars = 0
  readonly #openToolCalls = new Set<string>()
  readonly #toolArgumentChars = new Map<string, number>()

  constructor(invocationPublicId: string) {
    this.#invocationPublicId = invocationPublicId
  }

  get terminal(): boolean {
    return this.#terminal
  }

  #make(event: PdoProviderEventInput): PdoProviderEvent {
    if (this.#terminal) throw new Error("provider.protocol.event_after_terminal")
    if (!this.#ready && event.type !== "ready") throw new Error("provider.protocol.ready_required")
    if (this.#ready && event.type === "ready") throw new Error("provider.protocol.duplicate_ready")
    const normalized: PdoProviderEventInput = event.type === "finish" && this.#openToolCalls.size > 0
      ? { type: "protocol_violation", code: "provider.protocol.open_tool_call_at_finish" }
      : event
    const value = {
      schema_version: PROVIDER_EVENT_VERSION,
      invocation_public_id: this.#invocationPublicId,
      sequence: this.#sequence++,
      ...normalized,
    } as PdoProviderEvent
    this.#ready = true
    if (value.type === "finish" || value.type === "safe_error" || value.type === "protocol_violation") this.#terminal = true
    return value
  }

  ready(): PdoProviderEvent {
    return this.#make({ type: "ready" })
  }

  failure(error: unknown): PdoProviderEvent {
    const safe = safeError(error)
    return this.#make({ type: "safe_error", ...safe })
  }

  cancelled(): PdoProviderEvent {
    return this.#make({ type: "finish", reason: "cancelled" })
  }

  adapt(event: LLMEvent): readonly PdoProviderEvent[] {
    if (event.type === "text-delta") {
      this.#streamTextChars += event.text.length
      if (this.#streamTextChars > MAX_STREAM_TEXT_CHARS) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.oversized_stream" })]
      }
      return chunks(event.text).map((text) => this.#make({ type: "text_delta", text }))
    }
    if (event.type === "reasoning-delta") {
      this.#streamTextChars += event.text.length
      if (this.#streamTextChars > MAX_STREAM_TEXT_CHARS) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.oversized_stream" })]
      }
      return chunks(event.text).map((text) => this.#make({ type: "reasoning_delta", text }))
    }
    if (event.type === "tool-input-start") {
      if (this.#openToolCalls.has(event.id)) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.duplicate_tool_call" })]
      }
      this.#openToolCalls.add(event.id)
      this.#toolArgumentChars.set(event.id, 0)
      return [this.#make({ type: "tool_call_start", call_public_id: event.id, tool_name: event.name })]
    }
    if (event.type === "tool-input-delta") {
      if (!this.#openToolCalls.has(event.id)) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.tool_delta_without_start" })]
      }
      const total = (this.#toolArgumentChars.get(event.id) ?? 0) + event.text.length
      this.#toolArgumentChars.set(event.id, total)
      if (total > MAX_TOOL_ARGUMENT_CHARS) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.oversized_tool_arguments" })]
      }
      return chunks(event.text).map((arguments_delta) =>
        this.#make({ type: "tool_call_delta", call_public_id: event.id, arguments_delta }),
      )
    }
    if (event.type === "tool-input-end") {
      if (!this.#openToolCalls.delete(event.id)) {
        return [this.#make({ type: "protocol_violation", code: "provider.protocol.tool_end_without_start" })]
      }
      this.#toolArgumentChars.delete(event.id)
      return [this.#make({ type: "tool_call_end", call_public_id: event.id })]
    }
    if (event.type === "tool-result") {
      return [this.#make({ type: "tool_result", call_public_id: event.id, tool_name: event.name })]
    }
    if (event.type === "provider-error") {
      return [this.#make({
        type: "safe_error",
        code: event.classification === "context-overflow" ? "provider.context_overflow" : "provider.failed",
        retryable: event.retryable ?? false,
      })]
    }
    if (event.type === "finish") {
      const result: PdoProviderEvent[] = []
      const usage = usageEvent(event.usage)
      if (usage) result.push(this.#make({ type: "usage", ...usage }))
      const reason = event.reason === "length" ? "length" : "completed"
      result.push(this.#make({ type: "finish", reason }))
      return result
    }
    return []
  }
}
