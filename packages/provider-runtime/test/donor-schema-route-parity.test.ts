import assert from "node:assert/strict"
import { test } from "node:test"

import { Effect, Schema, Stream } from "effect"

import * as LLM from "../src/adopted/opencode/llm/llm"
import { isContextOverflow } from "../src/adopted/opencode/llm/provider-error"
import { parseToolInput } from "../src/adopted/opencode/llm/protocols/shared"
import { Framing } from "../src/adopted/opencode/llm/route/framing"
import { LLMClient } from "../src/adopted/opencode/llm/route/client"
import { ToolContent } from "../src/adopted/opencode/schema/llm"
import { buildModel } from "../src/static-registry"

test("the local schema shim accepts only the four adopted tool-content shapes", () => {
  const decode = Schema.decodeUnknownSync(ToolContent)
  assert.deepEqual(decode({ type: "text", text: "ok" }), { type: "text", text: "ok" })
  assert.deepEqual(decode({ type: "file", uri: "file:///a", mime: "text/plain" }), {
    type: "file", uri: "file:///a", mime: "text/plain",
  })
  assert.throws(() => decode({ type: "url", value: "https://example.com" }))
})

test("SSE framing survives fragmented bytes and drops keepalive and DONE frames", async () => {
  const encoder = new TextEncoder()
  const stream = Stream.fromIterable([
    encoder.encode(": keepalive\n\nda"),
    encoder.encode("ta: {\"one\":1}\n\ndata: [DO"),
    encoder.encode("NE]\n\ndata: {\"two\":2}\n\n"),
  ])
  const frames = await Effect.runPromise(Stream.runCollect(Framing.sse.frame(stream)))
  assert.deepEqual(Array.from(frames), ['{"one":1}', '{"two":2}'])
})

test("tool JSON and context-overflow normalization retain donor behavior", async () => {
  assert.deepEqual(await Effect.runPromise(parseToolInput("fixture", "zero_arg", "")), {})
  await assert.rejects(Effect.runPromise(parseToolInput("fixture", "broken", "{")), /Invalid JSON input/u)
  assert.equal(isContextOverflow("maximum context length exceeded"), true)
  assert.equal(isContextOverflow("ordinary validation failure"), false)
})

test("Anthropic, Gemini, and OpenAI-compatible routes lower into their native HTTP bodies", async () => {
  const cases = [
    {
      binding: { adapterId: "opencode.http.anthropic-messages", providerId: "anthropic", modelId: "claude-haiku-4-5", endpointProfileId: "anthropic.official" },
      protocol: "anthropic-messages",
      field: "messages",
    },
    {
      binding: { adapterId: "opencode.http.gemini", providerId: "google", modelId: "gemini-2.5-flash", endpointProfileId: "google.gemini-api" },
      protocol: "gemini",
      field: "contents",
    },
    {
      binding: { adapterId: "opencode.http.deepseek-openai-compatible", providerId: "deepseek", modelId: "deepseek-v4-flash", endpointProfileId: "deepseek.official" },
      protocol: "openai-chat",
      field: "messages",
    },
  ] as const
  for (const item of cases) {
    const model = buildModel({ ...item.binding, apiKey: "test-only-key" })
    const prepared = await Effect.runPromise(LLMClient.prepare(LLM.request({
      model,
      messages: [{ role: "user", content: "hello" }],
      generation: { maxTokens: 32 },
      tools: [],
      toolChoice: "none",
    })))
    assert.equal(prepared.protocol, item.protocol)
    assert.ok(item.field in (prepared.body as Record<string, unknown>))
  }
})
