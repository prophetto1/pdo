import assert from "node:assert/strict"
import {createHash} from "node:crypto"
import {
  existsSync,
  mkdtempSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs"
import {tmpdir} from "node:os"
import path from "node:path"
import {spawnSync} from "node:child_process"
import test from "node:test"
import {fileURLToPath} from "node:url"

import {loadModelsDevSource, readModelsDevPathManifest} from "../src/modelsdev-source.js"

const packageRoot = path.resolve(fileURLToPath(new URL("../../", import.meta.url)))
const repoRoot = path.resolve(packageRoot, "../..")
const custodyRoot = path.join(repoRoot, "third_party", "models-dev")

function runGit(cwd: string, args: string[], input?: string): string {
  const result = spawnSync("git", args, {cwd, input, encoding: "utf8", windowsHide: true})
  assert.equal(result.status, 0, result.stderr)
  return result.stdout.trim()
}

function createFixtureRepository(root: string): string {
  runGit(root, ["init", "--quiet"])
  runGit(root, ["config", "user.email", "fixture@pdo.local"])
  runGit(root, ["config", "user.name", "PDO Fixture"])
  const files = new Map([
    ["models/acme/base.toml", 'name = "Base"\ndescription = "Base fixture"\nfamily = "acme"\nrelease_date = "2026-01-01"\nlast_updated = "2026-01-01"\nattachment = false\nreasoning = false\ntool_call = true\nstructured_output = true\ntemperature = true\nopen_weights = false\n\n[limit]\ncontext = 1000\noutput = 100\n\n[modalities]\ninput = ["text"]\noutput = ["text"]\n'],
    ["providers/acme/provider.toml", 'name = "Acme"\nenv = ["ACME_API_KEY"]\nnpm = "@acme/provider"\ndoc = "https://example.test/models"\n'],
    ["providers/acme/models/base.toml", 'base_model = "acme/base"\n\n[cost]\ninput = 1\noutput = 2\n'],
  ])
  for (const [relative, content] of files) {
    const absolute = path.join(root, relative)
    mkdirSync(path.dirname(absolute), {recursive: true})
    writeFileSync(absolute, content, "utf8")
  }
  runGit(root, ["add", "--", ...files.keys()])
  const target = "base.toml"
  const targetOid = runGit(root, ["hash-object", "-w", "--stdin"], target)
  runGit(root, [
    "update-index",
    "--add",
    "--cacheinfo",
    `120000,${targetOid},providers/acme/models/link.toml`,
  ])
  runGit(root, ["commit", "--quiet", "-m", "fixture"])
  return runGit(root, ["rev-parse", "HEAD"])
}

function allBlobFiles(root: string): string[] {
  const output: string[] = []
  const visit = (directory: string): void => {
    for (const entry of readdirSync(directory, {withFileTypes: true})) {
      const absolute = path.join(directory, entry.name)
      if (entry.isDirectory()) visit(absolute)
      else output.push(path.relative(root, absolute).replaceAll("\\", "/"))
    }
  }
  visit(root)
  return output.sort()
}

test("the importer reads Git objects and materializes only manifest-authorized content hashes", () => {
  const fixtureRepo = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-git-"))
  const outputRoot = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-out-"))
  try {
    const commit = createFixtureRepository(fixtureRepo)
    const result = spawnSync(
      process.execPath,
      [
        path.join(repoRoot, "scripts", "import-models-dev.mjs"),
        "--repo",
        fixtureRepo,
        "--commit",
        commit,
        "--output-root",
        outputRoot,
        "--mode",
        "full",
      ],
      {encoding: "utf8", windowsHide: true},
    )
    assert.equal(result.status, 0, result.stderr)
    const records = readModelsDevPathManifest(path.join(outputRoot, "source", "paths.jsonl"))
    assert.equal(records.length, 4)
    assert.equal(records.filter((record) => record.mode === "120000").length, 1)
    const expectedBlobPaths = [...new Set(records.map((record) =>
      `${record.sha256.slice(0, 2)}/${record.sha256}`,
    ))].sort()
    assert.deepEqual(
      allBlobFiles(path.join(outputRoot, "source", "blobs", "sha256")),
      expectedBlobPaths,
    )
    for (const record of records) {
      const blob = readFileSync(
        path.join(outputRoot, "source", "blobs", "sha256", record.sha256.slice(0, 2), record.sha256),
      )
      assert.equal(createHash("sha256").update(blob).digest("hex"), record.sha256)
    }
  } finally {
    rmSync(fixtureRepo, {recursive: true, force: true})
    rmSync(outputRoot, {recursive: true, force: true})
  }
})

test("the importer rejects an output tree redirected through a directory link", () => {
  const fixtureRepo = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-git-"))
  const outputRoot = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-out-"))
  const outsideRoot = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-outside-"))
  try {
    const commit = createFixtureRepository(fixtureRepo)
    symlinkSync(outsideRoot, path.join(outputRoot, "source"), process.platform === "win32" ? "junction" : "dir")
    const result = spawnSync(
      process.execPath,
      [
        path.join(repoRoot, "scripts", "import-models-dev.mjs"),
        "--repo",
        fixtureRepo,
        "--commit",
        commit,
        "--output-root",
        outputRoot,
        "--mode",
        "inventory",
      ],
      {encoding: "utf8", windowsHide: true},
    )
    assert.notEqual(result.status, 0)
    assert.match(result.stderr, /link|symlink|redirect|escape/i)
    assert.equal(existsSync(path.join(outsideRoot, "paths.jsonl")), false)
  } finally {
    rmSync(fixtureRepo, {recursive: true, force: true})
    rmSync(outputRoot, {recursive: true, force: true})
    rmSync(outsideRoot, {recursive: true, force: true})
  }
})

test("the custody loader rejects a content-addressed directory redirected through a link", () => {
  const custody = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-custody-"))
  const outsideRoot = mkdtempSync(path.join(tmpdir(), "pdo-modelsdev-blob-outside-"))
  try {
    const content = Buffer.from('name = "Acme"\nenv = ["ACME_API_KEY"]\nnpm = "x"\ndoc = "x"\n')
    const sha256 = createHash("sha256").update(content).digest("hex")
    const record = {
      path_b64url: Buffer.from("providers/acme/provider.toml").toString("base64url"),
      mode: "100644",
      object_id: "a".repeat(40),
      sha256,
      size: content.length,
    }
    mkdirSync(path.join(custody, "source", "blobs", "sha256"), {recursive: true})
    writeFileSync(path.join(custody, "source", "paths.jsonl"), `${JSON.stringify(record)}\n`)
    writeFileSync(path.join(outsideRoot, sha256), content)
    symlinkSync(
      outsideRoot,
      path.join(custody, "source", "blobs", "sha256", sha256.slice(0, 2)),
      process.platform === "win32" ? "junction" : "dir",
    )
    assert.throws(() => loadModelsDevSource(custody), /link|redirect|regular directory/i)
  } finally {
    rmSync(custody, {recursive: true, force: true})
    rmSync(outsideRoot, {recursive: true, force: true})
  }
})

test("committed Models.dev custody is complete, internally hashed, and count-pinned", () => {
  const source = loadModelsDevSource(custodyRoot)
  assert.equal(source.records.length, 8033)
  assert.equal(source.providerModelPaths.length, 7467)
  assert.equal(source.baseModelPaths.length, 362)
  assert.equal(source.providerPaths.length, 204)
  assert.equal(source.records.filter((record) => record.mode === "120000").length, 176)
  assert.equal(source.records.filter((record) => source.isWindowsIncompatible(record)).length, 212)
  source.verifyAllBlobs()
})
