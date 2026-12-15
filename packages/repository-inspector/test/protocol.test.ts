import assert from "node:assert/strict"
import test from "node:test"

import * as inspectorApi from "../src/index.js"

const dynamicApi = inspectorApi as Record<string, unknown>

function requireFunction(name: string): (...args: unknown[]) => unknown {
  const candidate = dynamicApi[name]
  assert.equal(
    typeof candidate,
    "function",
    `Repository Inspector protocol behavior is not implemented: ${name}`,
  )
  return candidate as (...args: unknown[]) => unknown
}

test("process request parser rejects unknown fields and browser-selected authority", () => {
  const parseProcessRequest = requireFunction("parseProcessRequest")
  assert.throws(() =>
    parseProcessRequest({
      schema_version: "pdo.repository-inspector.process-request.v1",
      run_id: "rir_00000000000000000000000000000000",
      inspector_id: "icons",
      mode: "inspect",
      repository_root: "E:/fixture",
      source_manifest: [],
      effective_config: {},
      rule_set: [],
      limits: {},
      output_directory: "E:/attacker-selected-output",
    }),
  )
})

test("process result parser rejects path-shaped evidence and oversized context", () => {
  const parseProcessResult = requireFunction("parseProcessResult")
  assert.throws(() =>
    parseProcessResult({
      schema_version: "pdo.repository-inspector.process-result.v1",
      run_id: "rir_00000000000000000000000000000000",
      inspector_id: "icons",
      mode: "inspect",
      outcome: "not_evaluated",
      groups: [],
      occurrences: [
        {
          occurrence_id: "../../escape",
          path: "../outside.tsx",
          context: "x".repeat(241),
        },
      ],
      findings: [],
      warnings: [],
    }),
  )
})

test("protocol exports the exact versioned process schema identities", () => {
  assert.equal(
    dynamicApi.PROCESS_REQUEST_SCHEMA_VERSION,
    "pdo.repository-inspector.process-request.v1",
    "process request schema identity is not implemented",
  )
  assert.equal(
    dynamicApi.PROCESS_RESULT_SCHEMA_VERSION,
    "pdo.repository-inspector.process-result.v1",
    "process result schema identity is not implemented",
  )
})
