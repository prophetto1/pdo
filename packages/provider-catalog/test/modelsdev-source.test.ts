import assert from "node:assert/strict"
import {createHash} from "node:crypto"
import test from "node:test"

import {
  createModelsDevSource,
  isWindowsIncompatibleLogicalPath,
  type ModelsDevPathRecord,
} from "../src/modelsdev-source.js"
import {parseModelsDevProvider, parseModelsDevProviderModel} from "../src/modelsdev-schema.js"

const pathBytes = (value: string): string => Buffer.from(value, "utf8").toString("base64url")
const digest = (value: Buffer): string => createHash("sha256").update(value).digest("hex")

function record(
  path: string,
  content: Buffer,
  mode: ModelsDevPathRecord["mode"] = "100644",
): ModelsDevPathRecord {
  return {
    path_b64url: pathBytes(path),
    mode,
    object_id: "a".repeat(40),
    sha256: digest(content),
    size: content.length,
    ...(mode === "120000" ? {symlink_target_b64url: content.toString("base64url")} : {}),
  }
}

test("logical resolution follows Git symlinks and one-line relative pointers", () => {
  const base = Buffer.from('name = "Base"\n', "utf8")
  const link = Buffer.from("base.toml", "utf8")
  const pointer = Buffer.from("link.toml\n", "utf8")
  const records = [
    record("providers/acme/models/base.toml", base),
    record("providers/acme/models/link.toml", link, "120000"),
    record("providers/acme/models/pointer.toml", pointer),
  ]
  const blobs = new Map(records.map((item, index) => [item.sha256, [base, link, pointer][index]!]))
  const source = createModelsDevSource(records, (sha256) => blobs.get(sha256)!)

  assert.equal(source.resolveText("providers/acme/models/link.toml"), base.toString("utf8"))
  assert.equal(source.resolveText("providers/acme/models/pointer.toml"), base.toString("utf8"))
})

test("logical resolution rejects traversal, absolute targets, missing targets, and cycles", () => {
  const traversal = Buffer.from("../../../../escape.toml", "utf8")
  const absolute = Buffer.from("/absolute.toml", "utf8")
  const first = Buffer.from("second.toml", "utf8")
  const second = Buffer.from("first.toml", "utf8")
  const records = [
    record("providers/acme/models/absolute.toml", absolute, "120000"),
    record("providers/acme/models/first.toml", first, "120000"),
    record("providers/acme/models/second.toml", second, "120000"),
    record("providers/acme/models/traversal.toml", traversal, "120000"),
  ]
  const blobs = new Map([
    [digest(absolute), absolute],
    [digest(first), first],
    [digest(second), second],
    [digest(traversal), traversal],
  ])
  const source = createModelsDevSource(records, (sha256) => blobs.get(sha256)!)
  assert.throws(() => source.resolveText("providers/acme/models/traversal.toml"), /escapes|missing/i)
  assert.throws(() => source.resolveText("providers/acme/models/absolute.toml"), /absolute/i)
  assert.throws(() => source.resolveText("providers/acme/models/first.toml"), /cycle/i)

  const invalidPath = record("../escape.toml", Buffer.from("x"))
  assert.throws(() => createModelsDevSource([invalidPath], () => Buffer.from("x")), /path/i)
})

test("manifest validation rejects duplicate paths, blob hash mismatch, and bad symlink metadata", () => {
  const content = Buffer.from('name = "Acme"\n')
  const item = record("providers/acme/provider.toml", content)
  assert.throws(() => createModelsDevSource([item, item], () => content), /duplicate/i)
  assert.throws(
    () => createModelsDevSource([{...item, sha256: "f".repeat(64)}], () => content),
    /hash/i,
  )
  assert.throws(
    () => createModelsDevSource([{...item, mode: "120000"}], () => content),
    /symlink/i,
  )
})

test("Windows-incompatible logical paths are identified without materializing them", () => {
  assert.equal(isWindowsIncompatibleLogicalPath("providers/acme/models/name:variant.toml"), true)
  assert.equal(isWindowsIncompatibleLogicalPath("providers/acme/models/CON.toml"), true)
  assert.equal(isWindowsIncompatibleLogicalPath("providers/acme/models/normal.toml"), false)
})

test("Models.dev provider and model source schemas are closed over required source facts", () => {
  assert.equal(
    parseModelsDevProvider({
      name: "Acme",
      env: ["ACME_API_KEY"],
      npm: "@acme/provider",
      doc: "https://example.test/models",
    }).name,
    "Acme",
  )
  assert.throws(() =>
    parseModelsDevProvider({name: "Acme", env: [], npm: "@acme/provider", doc: "x"}),
  )
  assert.throws(() => parseModelsDevProviderModel({cost: {input: -1, output: 1}}))
  assert.throws(() => parseModelsDevProviderModel({
    reasoning_options: [{type: "budget_tokens", min: 2048, max: 1024}],
  }))
})
