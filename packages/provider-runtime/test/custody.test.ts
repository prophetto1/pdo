import assert from "node:assert/strict"
import { test } from "node:test"

// The repository-level custody executable is JavaScript by design.
// @ts-expect-error it has no competing TypeScript declaration surface
import { checkProviderRuntimeCustody } from "../../../scripts/check-provider-runtime-custody.mjs"

test("the adopted OpenCode source set is exact and custody-bound", () => {
  assert.deepEqual(checkProviderRuntimeCustody(), { rows: 45, take: 36, adapt: 9 })
})
