import assert from "node:assert/strict"
import { createServer } from "node:http"
import { test } from "node:test"

import {
  executeInvocation,
  parseInputFrame,
  type CancelFrame,
  type CredentialBootstrapFrame,
  type InvocationRequestFrame,
} from "../src/pdo-entry"
import { PdoEventAdapter, type PdoProviderEvent } from "../src/pdo-events"

const invocation = "invocation-protocol-1"

const bootstrap = (baseUrl: string): CredentialBootstrapFrame => {
  process.env.PDO_PROVIDER_RUNTIME_TEST_MODE = "1"
  process.env.PDO_PROVIDER_TEST_BASE_URL = baseUrl
  return {
    schema_version: "pdo.provider-invocation.v1",
    type: "credential_bootstrap",
    invocation_public_id: invocation,
    adapter_id: "opencode.http.openai-compatible",
    provider_id: "pdo-test",
    model_id: "pdo-test-model",
    endpoint_profile_id: "pdo.test.openai-compatible",
    api_key: "fixture-secret-never-output",
  }
}

const request: InvocationRequestFrame = {
  schema_version: "pdo.provider-invocation.v1",
  type: "invoke",
  invocation_public_id: invocation,
  messages: [{ role: "user", content: "Say hello" }],
  max_output_tokens: 32,
}

test("input frames are closed, versioned, bounded, and keep raw endpoints out", () => {
  const toolRefusalCancel: CancelFrame = {
    schema_version: "pdo.provider-invocation.v1",
    type: "cancel",
    invocation_public_id: invocation,
    reason: "unsupported_harness_capability",
  }
  assert.deepEqual(parseInputFrame(JSON.stringify(request)), request)
  assert.deepEqual(parseInputFrame(JSON.stringify(toolRefusalCancel)), toolRefusalCancel)
  assert.throws(() => parseInputFrame(JSON.stringify({ ...request, base_url: "https://evil.example" })), /invalid_fields/u)
  assert.throws(() => parseInputFrame(JSON.stringify({ ...request, schema_version: "v2" })), /unsupported_version/u)
  assert.throws(() => parseInputFrame("{"), /invalid_json/u)
  assert.throws(() => parseInputFrame(JSON.stringify({ ...request, messages: [] })), /invalid_request/u)
})

test("the PDO event adapter produces monotonic bounded events without donor metadata", () => {
  const beforeReady = new PdoEventAdapter("before-ready")
  assert.throws(
    () => beforeReady.adapt({ type: "text-delta", id: "text-0", text: "no" }),
    /ready_required/u,
  )
  const adapter = new PdoEventAdapter(invocation)
  const events = [
    adapter.ready(),
    ...adapter.adapt({ type: "text-delta", id: "text-0", text: "x".repeat(40_000), providerMetadata: { secret: { value: "no" } } }),
    ...adapter.adapt({ type: "finish", reason: "stop" }),
  ]
  assert.deepEqual(events.map((event) => event.sequence), [0, 1, 2, 3])
  assert.deepEqual(events.map((event) => event.type), ["ready", "text_delta", "text_delta", "finish"])
  assert.ok(events.every((event) => !JSON.stringify(event).includes("providerMetadata")))
  assert.ok(events.filter((event) => event.type === "text_delta").every((event) => event.text.length <= 32_768))
  assert.throws(() => adapter.failure(new Error("after terminal")), /event_after_terminal/u)

  const toolOrder = new PdoEventAdapter("tool-order")
  toolOrder.ready()
  assert.deepEqual(
    toolOrder.adapt({ type: "tool-input-delta", id: "call-1", name: "lookup", text: "{}" })[0]?.type,
    "protocol_violation",
  )
})

test("provider delta chunks preserve UTF-16 surrogate pairs", () => {
  const adapter = new PdoEventAdapter("unicode-boundary")
  adapter.ready()
  const original = `${"x".repeat(32_767)}\u{1F600}tail`
  const emitted = adapter.adapt({ type: "text-delta", id: "text-unicode", text: original })
  const textChunks = emitted.map((event) => {
    if (event.type !== "text_delta") throw new Error(`unexpected event type: ${event.type}`)
    return event.text
  })

  assert.equal(textChunks.length, 2)
  assert.ok(textChunks.every((text) => text.length <= 32_768))
  for (const text of textChunks) {
    const firstCodeUnit = text.charCodeAt(0)
    const lastCodeUnit = text.charCodeAt(text.length - 1)
    assert.equal(firstCodeUnit >= 0xDC00 && firstCodeUnit <= 0xDFFF, false)
    assert.equal(lastCodeUnit >= 0xD800 && lastCodeUnit <= 0xDBFF, false)
  }
  assert.equal(textChunks.join(""), original)
  assert.equal(textChunks.map((text) => Buffer.from(text, "utf8").toString("utf8")).join(""), original)
})

test("surrogate-safe saturated chunks remain monotonic when an extra delta is required", () => {
  const adapter = new PdoEventAdapter("unicode-saturated-boundary")
  const ready = adapter.ready()
  const original = `${"x".repeat(32_767)}\u{1F600}${"y".repeat(32_767)}`
  const emitted = adapter.adapt({ type: "text-delta", id: "text-unicode-saturated", text: original })
  const finished = adapter.adapt({ type: "finish", reason: "stop" })
  const textChunks = emitted.map((event) => {
    if (event.type !== "text_delta") throw new Error(`unexpected event type: ${event.type}`)
    return event.text
  })

  assert.deepEqual(textChunks.map((text) => text.length), [32_767, 32_768, 1])
  assert.deepEqual([ready, ...emitted, ...finished].map((event) => event.sequence), [0, 1, 2, 3, 4])
  for (const text of textChunks) {
    const firstCodeUnit = text.charCodeAt(0)
    const lastCodeUnit = text.charCodeAt(text.length - 1)
    assert.equal(firstCodeUnit >= 0xDC00 && firstCodeUnit <= 0xDFFF, false)
    assert.equal(lastCodeUnit >= 0xD800 && lastCodeUnit <= 0xDBFF, false)
  }
  assert.equal(textChunks.join(""), original)
  assert.equal(textChunks.map((text) => Buffer.from(text, "utf8").toString("utf8")).join(""), original)
})

test("a local fragmented SSE stream becomes the normalized PDO event contract", async (context) => {
  let receivedPath = ""
  let receivedAuthorization = ""
  const server = createServer((incoming, response) => {
    receivedPath = incoming.url ?? ""
    receivedAuthorization = incoming.headers.authorization ?? ""
    incoming.resume()
    response.writeHead(200, { "content-type": "text/event-stream" })
    response.write('data: {"choices":[{"delta":{"content":"Hel')
    response.write('lo "},"finish_reason":null}],"usage":null}\n\n')
    response.write('data: {"choices":[{"delta":{"content":"PDO"},"finish_reason":"stop"}],')
    response.write('"usage":{"prompt_tokens":2,"completion_tokens":2,"total_tokens":4}}\n\n')
    response.end("data: [DONE]\n\n")
  })
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve))
  context.after(() => new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve())))
  const address = server.address()
  assert.ok(address && typeof address === "object")
  const events: PdoProviderEvent[] = []
  await executeInvocation(
    bootstrap(`http://127.0.0.1:${address.port}/v1`),
    request,
    new AbortController().signal,
    { write: (event) => events.push(event) },
  )
  assert.equal(receivedPath, "/v1/chat/completions")
  assert.equal(receivedAuthorization, "Bearer fixture-secret-never-output")
  assert.deepEqual(events.map((event) => event.type), ["ready", "text_delta", "text_delta", "usage", "finish"])
  assert.deepEqual(events.map((event) => event.sequence), [0, 1, 2, 3, 4])
  assert.equal(events.filter((event) => event.type === "text_delta").map((event) => event.text).join(""), "Hello PDO")
  assert.ok(events.every((event) => !JSON.stringify(event).includes("fixture-secret-never-output")))
})
