import { createHash } from "node:crypto"
import { mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs"
import path from "node:path"
import { spawnSync } from "node:child_process"
import { pathToFileURL } from "node:url"

import { build } from "esbuild"

const packageRoot = path.resolve(import.meta.dirname, "..")
const repositoryRoot = path.resolve(packageRoot, "..", "..")
const distRoot = path.join(packageRoot, "dist")
const testDistRoot = path.join(packageRoot, ".test-dist")
const runtimeOutput = path.join(distRoot, "pdo-provider-runtime.mjs")
const schemaPath = path.join(repositoryRoot, "packages", "provider-catalog", "generated", "contracts", "provider-catalog.v1.schema.json")
const catalogPath = path.join(repositoryRoot, "packages", "provider-catalog", "generated", "llm-catalog.v1.json")
const forbiddenInputSegments = [
  "/providers/amazon-bedrock.ts",
  "/providers/azure.ts",
  "/providers/cloudflare.ts",
  "/providers/github-copilot.ts",
  "/providers/openrouter.ts",
  "/route/transport/websocket.ts",
]
const forbiddenBundlePatterns = [
  /WebSocketExecutor/u,
  /responsesWebSocket/u,
  /AmazonBedrock/u,
  /GitHubCopilot/u,
  /@aws-sdk/u,
  /dynamic npm/u,
]

const sha256 = (value) => createHash("sha256").update(value).digest("hex")
const normalizedTextHash = (filename) => sha256(readFileSync(filename, "utf8").replace(/\r\n/gu, "\n"))

const runtimeBuild = async () => {
  rmSync(distRoot, { recursive: true, force: true })
  mkdirSync(distRoot, { recursive: true })
  const result = await build({
    absWorkingDir: repositoryRoot,
    entryPoints: [path.join(packageRoot, "src", "pdo-entry.ts")],
    outfile: runtimeOutput,
    bundle: true,
    platform: "node",
    format: "esm",
    target: "node22",
    packages: "bundle",
    sourcemap: false,
    legalComments: "none",
    treeShaking: true,
    metafile: true,
    define: {
      __PDO_PROVIDER_TEST_RUNTIME__: "false",
      __PDO_PROVIDER_RUNTIME_ENTRY__: "true",
      "process.env.NODE_ENV": '"production"',
    },
    logLevel: "silent",
  })
  const inputs = Object.keys(result.metafile.inputs).map((value) => value.replaceAll("\\", "/"))
  const forbiddenInputs = inputs.filter((input) => forbiddenInputSegments.some((segment) => input.endsWith(segment)))
  if (forbiddenInputs.length > 0) throw new Error(`forbidden provider runtime inputs: ${forbiddenInputs.join(", ")}`)
  const bundle = readFileSync(runtimeOutput)
  const bundleText = bundle.toString("utf8")
  const forbiddenPatterns = forbiddenBundlePatterns.filter((pattern) => pattern.test(bundleText))
  if (forbiddenPatterns.length > 0) throw new Error(`forbidden provider runtime symbols: ${forbiddenPatterns.join(", ")}`)
  const artifactHash = sha256(bundle)
  const entry = await import(`${pathToFileURL(runtimeOutput).href}?sha256=${artifactHash}`)
  if (typeof entry.runtimeAdapterDescriptors !== "function") throw new Error("runtime descriptor export is missing")
  const schemaHash = normalizedTextHash(schemaPath)
  const catalog = JSON.parse(readFileSync(catalogPath, "utf8"))
  const modelTargets = new Set(catalog.llm_models.map((model) => `${model.provider_id}\0${model.model_id}`))
  const adapters = entry.runtimeAdapterDescriptors(artifactHash)
  for (const adapter of adapters) {
    for (const providerId of adapter.provider_ids) {
      for (const modelId of adapter.model_ids) {
        if (!modelTargets.has(`${providerId}\0${modelId}`)) {
          throw new Error(`runtime target missing from catalog: ${providerId}/${modelId}`)
        }
      }
    }
  }
  const manifest = {
    schema_version: "pdo.provider-catalog.v1",
    schema_hash: schemaHash,
    source_revision: "pdo-provider-runtime:1",
    adapters,
  }
  writeFileSync(path.join(distRoot, "llm-adapter-manifest.v1.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8")
  writeFileSync(path.join(distRoot, "build-metafile.json"), `${JSON.stringify(result.metafile, null, 2)}\n`, "utf8")
}

const testBuild = async () => {
  rmSync(testDistRoot, { recursive: true, force: true })
  mkdirSync(testDistRoot, { recursive: true })
  const entries = readdirSync(path.join(packageRoot, "test"))
    .filter((name) => name.endsWith(".test.ts"))
    .sort()
    .map((name) => path.join(packageRoot, "test", name))
  if (entries.length !== 5) throw new Error(`expected exactly five provider runtime tests, found ${entries.length}`)
  await build({
    absWorkingDir: repositoryRoot,
    entryPoints: entries,
    outdir: testDistRoot,
    entryNames: "[name]",
    bundle: true,
    platform: "node",
    format: "esm",
    target: "node22",
    packages: "bundle",
    sourcemap: false,
    legalComments: "none",
    define: {
      __PDO_PROVIDER_TEST_RUNTIME__: "true",
      __PDO_PROVIDER_RUNTIME_ENTRY__: "false",
      "process.env.NODE_ENV": '"test"',
    },
    logLevel: "silent",
  })
  await build({
    absWorkingDir: repositoryRoot,
    entryPoints: [path.join(packageRoot, "src", "pdo-entry.ts")],
    outfile: path.join(testDistRoot, "pdo-provider-runtime.mjs"),
    bundle: true,
    platform: "node",
    format: "esm",
    target: "node22",
    packages: "bundle",
    sourcemap: false,
    legalComments: "none",
    treeShaking: true,
    define: {
      __PDO_PROVIDER_TEST_RUNTIME__: "true",
      __PDO_PROVIDER_RUNTIME_ENTRY__: "true",
      "process.env.NODE_ENV": '"test"',
    },
    logLevel: "silent",
  })
}

await runtimeBuild()
const runTests = process.argv.includes("--tests")
const prepareTests = process.argv.includes("--prepare-tests")
if (runTests || prepareTests) {
  await testBuild()
}
if (runTests) {
  try {
    const testFiles = readdirSync(testDistRoot)
      .filter((name) => name.endsWith(".test.js"))
      .sort()
      .map((name) => path.join(testDistRoot, name))
    const result = spawnSync(process.execPath, ["--test", ...testFiles], {
      cwd: packageRoot,
      stdio: "inherit",
    })
    if (result.error) throw result.error
    if (result.status !== 0) process.exitCode = result.status ?? 1
  } finally {
    rmSync(testDistRoot, { recursive: true, force: true })
  }
}
