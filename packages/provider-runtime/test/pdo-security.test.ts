import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createServer } from "node:http"
import path from "node:path"
import { test } from "node:test"

import { executeInvocation, type CredentialBootstrapFrame, type InvocationRequestFrame } from "../src/pdo-entry"
import type { PdoProviderEvent } from "../src/pdo-events"
import { isPublicAddress, resolveEndpointProfile } from "../src/static-registry"

const makeFrames = (baseUrl: string, secret = "security-fixture-secret") => {
  process.env.PDO_PROVIDER_RUNTIME_TEST_MODE = "1"
  process.env.PDO_PROVIDER_TEST_BASE_URL = baseUrl
  const bootstrap: CredentialBootstrapFrame = {
    schema_version: "pdo.provider-invocation.v1",
    type: "credential_bootstrap",
    invocation_public_id: "invocation-security-1",
    adapter_id: "opencode.http.openai-compatible",
    provider_id: "pdo-test",
    model_id: "pdo-test-model",
    endpoint_profile_id: "pdo.test.openai-compatible",
    api_key: secret,
  }
  const request: InvocationRequestFrame = {
    schema_version: "pdo.provider-invocation.v1",
    type: "invoke",
    invocation_public_id: bootstrap.invocation_public_id,
    messages: [{ role: "user", content: "hello" }],
    max_output_tokens: 16,
  }
  return { bootstrap, request }
}

test("endpoint authority rejects unknown, credentialed, private, and non-HTTP production inputs", () => {
  assert.throws(() => resolveEndpointProfile("tenant.supplied"), /endpoint_profile_unknown/u)
  process.env.PDO_PROVIDER_RUNTIME_TEST_MODE = "1"
  for (const value of [
    "https://127.0.0.1:9000/v1",
    "http://user:password@127.0.0.1:9000/v1",
    "file:///tmp/provider",
  ]) {
    process.env.PDO_PROVIDER_TEST_BASE_URL = value
    assert.throws(() => resolveEndpointProfile("pdo.test.openai-compatible"), /test_endpoint_rejected/u)
  }
  assert.equal(isPublicAddress("127.0.0.1"), false)
  assert.equal(isPublicAddress("169.254.169.254"), false)
  assert.equal(isPublicAddress("10.1.2.3"), false)
  assert.equal(isPublicAddress("::1"), false)
  assert.equal(isPublicAddress("8.8.8.8"), true)
})

test("HTTP redirects are not followed and credential material never reaches normalized output", async (context) => {
  let redirectTargetRequests = 0
  const secret = "security-fixture-secret"
  const server = createServer((incoming, response) => {
    incoming.resume()
    if (incoming.url === "/redirect-target") {
      redirectTargetRequests += 1
      response.writeHead(200, { "content-type": "text/event-stream" })
      response.end(`data: {"leaked":"${secret}"}\n\n`)
      return
    }
    response.writeHead(302, { location: "/redirect-target" })
    response.end(`api_key=${secret}`)
  })
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve))
  context.after(() => new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve())))
  const address = server.address()
  assert.ok(address && typeof address === "object")
  const frames = makeFrames(`http://127.0.0.1:${address.port}/v1`, secret)
  const events: PdoProviderEvent[] = []
  await executeInvocation(frames.bootstrap, frames.request, new AbortController().signal, {
    write: (event) => events.push(event),
  })
  assert.equal(redirectTargetRequests, 0)
  assert.deepEqual(events.map((event) => event.type), ["ready", "safe_error"])
  assert.ok(events.every((event) => !JSON.stringify(event).includes(secret)))
})

test("the production bundle contains no cut transport/provider surface or source map", () => {
  const packageRoot = path.resolve(import.meta.dirname, "..")
  const bundle = readFileSync(path.join(packageRoot, "dist", "pdo-provider-runtime.mjs"), "utf8")
  for (const value of ["WebSocketExecutor", "responsesWebSocket", "AmazonBedrock", "GitHubCopilot", "@aws-sdk"]) {
    assert.equal(bundle.includes(value), false, value)
  }
  assert.equal(bundle.includes("sourceMappingURL"), false)
})

test("every esbuild target uses the canonical repository working directory", () => {
  const packageRoot = path.resolve(import.meta.dirname, "..")
  const buildScript = readFileSync(path.join(packageRoot, "scripts", "build.mjs"), "utf8")
  assert.equal(buildScript.match(/absWorkingDir: repositoryRoot/gu)?.length, 3)
})
