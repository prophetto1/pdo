import { createHash } from "node:crypto"
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs"
import path from "node:path"
import { pathToFileURL } from "node:url"

const findRepositoryRoot = () => {
  for (const start of [process.cwd(), import.meta.dirname]) {
    let candidate = path.resolve(start)
    while (true) {
      if (existsSync(path.join(candidate, "pnpm-workspace.yaml")) &&
          existsSync(path.join(candidate, "packages", "provider-runtime", "SOURCE_MANIFEST.json"))) return candidate
      const parent = path.dirname(candidate)
      if (parent === candidate) break
      candidate = parent
    }
  }
  throw new Error("PDO repository root was not found")
}

const repositoryRoot = findRepositoryRoot()
const manifestPath = path.join(repositoryRoot, "packages", "provider-runtime", "SOURCE_MANIFEST.json")
const adoptedRoot = path.join(repositoryRoot, "packages", "provider-runtime", "src", "adopted", "opencode")
const licensePath = path.join(repositoryRoot, "third_party", "opencode", "LICENSE")
const provenancePath = path.join(repositoryRoot, "third_party", "opencode", "PROVENANCE.md")
const expectedCommit = "38e10eb1408feb700021b8e8766fb0ab41bf84e2"
const expectedLicenseHash = "625f0f619133f89bbbb2abe37369613dfa1885eba1e50d02170deb62bb42cb6b"
const expectedAdapted = new Set([
  "packages/llm/src/protocols/openai-responses.ts",
  "packages/llm/src/providers/index.ts",
  "packages/llm/src/providers/openai.ts",
  "packages/llm/src/route/client.ts",
  "packages/llm/src/route/index.ts",
  "packages/llm/src/route/transport/index.ts",
  "packages/llm/src/schema/ids.ts",
  "packages/llm/src/schema/messages.ts",
  "packages/schema/src/llm.ts",
])
const forbiddenText = [
  /from\s+["'][^"']*websocket["']/u,
  /WebSocketExecutor/u,
  /responsesWebSocket/u,
  /AmazonBedrock/u,
  /GitHubCopilot/u,
  /@aws-sdk/u,
]

const sha256 = (value) => createHash("sha256").update(value).digest("hex")
const canonicalSourceBytes = (value) => Buffer.from(
  value.toString("utf8").replace(/\r\n/gu, "\n").replace(/\n/gu, "\r\n"),
  "utf8",
)
const relative = (filename) => path.relative(repositoryRoot, filename).replaceAll("\\", "/")

const descendants = (root) => {
  const values = []
  const visit = (directory) => {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const absolute = path.join(directory, entry.name)
      if (entry.isDirectory()) visit(absolute)
      else if (entry.isFile()) values.push(relative(absolute))
      else throw new Error(`non-regular adopted source: ${relative(absolute)}`)
    }
  }
  visit(root)
  return values.sort()
}

export const checkProviderRuntimeCustody = () => {
  const manifest = JSON.parse(readFileSync(manifestPath, "utf8"))
  if (manifest.schema_version !== 1 || manifest.donor_repository !== "https://github.com/sst/opencode" ||
      manifest.donor_commit !== expectedCommit || manifest.license !== "MIT" || !Array.isArray(manifest.rows) ||
      manifest.rows.length !== 45) throw new Error("provider runtime source manifest header is invalid")
  const destinations = manifest.rows.map((row) => row.destination).sort()
  const actual = descendants(adoptedRoot)
  if (JSON.stringify(destinations) !== JSON.stringify(actual)) throw new Error("provider runtime adopted source set drifted")
  if (new Set(destinations).size !== destinations.length) throw new Error("duplicate provider runtime destination")
  const adapted = new Set()
  for (const row of manifest.rows) {
    const keys = Object.keys(row).sort()
    if (JSON.stringify(keys) !== JSON.stringify([
      "destination", "disposition", "donor_blob", "donor_path", "donor_sha256", "local_sha256", "parity_tests",
    ])) throw new Error(`invalid provider runtime manifest row: ${row.destination}`)
    if (!/^packages\/(?:llm\/src|schema\/src)\/[A-Za-z0-9_./-]+\.ts$/u.test(row.donor_path) ||
        !/^packages\/provider-runtime\/src\/adopted\/opencode\/[A-Za-z0-9_./-]+\.ts$/u.test(row.destination) ||
        !/^[a-f0-9]{40}$/u.test(row.donor_blob) || !/^[a-f0-9]{64}$/u.test(row.donor_sha256) ||
        !/^[a-f0-9]{64}$/u.test(row.local_sha256) || !["TAKE", "ADAPT"].includes(row.disposition) ||
        JSON.stringify(row.parity_tests) !== JSON.stringify(["donor-provider-parity", "donor-schema-route-parity"])) {
      throw new Error(`invalid provider runtime custody row: ${row.destination}`)
    }
    const absolute = path.resolve(repositoryRoot, row.destination)
    const containment = path.relative(adoptedRoot, absolute)
    if (containment.startsWith("..") || path.isAbsolute(containment) || !statSync(absolute).isFile()) {
      throw new Error(`provider runtime destination escapes custody root: ${row.destination}`)
    }
    const bytes = readFileSync(absolute)
    if (sha256(canonicalSourceBytes(bytes)) !== row.local_sha256) {
      throw new Error(`provider runtime local hash drifted: ${row.destination}`)
    }
    if (row.disposition === "TAKE" && row.local_sha256 !== row.donor_sha256) {
      throw new Error(`TAKE row differs from donor bytes: ${row.destination}`)
    }
    if (row.disposition === "ADAPT") adapted.add(row.donor_path)
    const text = bytes.toString("utf8")
    if (forbiddenText.some((pattern) => pattern.test(text))) throw new Error(`forbidden donor surface: ${row.destination}`)
  }
  if (JSON.stringify([...adapted].sort()) !== JSON.stringify([...expectedAdapted].sort())) {
    throw new Error("provider runtime adaptation set drifted")
  }
  const record = manifest.rows.find((row) => row.donor_path === "packages/llm/src/utils/record.ts")
  if (!record || record.donor_blob !== "a121fbde11a543fc674b2037fc051124492c1775" ||
      record.donor_sha256 !== "509f5505d91ffa6afcbfd4bd7d69d4236ad29330798498a4ee04904a0a3a8958") {
    throw new Error("required OpenCode record helper custody is invalid")
  }
  if (!Array.isArray(manifest.excluded_tests) || manifest.excluded_tests.length !== 2 ||
      !manifest.excluded_tests.some((entry) => entry.cases.includes("websocket route")) ||
      !manifest.excluded_tests.every((entry) => entry.cases.some((value) => /Azure|websocket/u.test(value)))) {
    throw new Error("provider runtime donor-test exclusions are incomplete")
  }
  const normalizedLicense = readFileSync(licensePath, "utf8").replace(/\r\n/gu, "\n")
  if (sha256(normalizedLicense) !== expectedLicenseHash) throw new Error("OpenCode license drifted")
  const provenance = readFileSync(provenancePath, "utf8")
  if (!provenance.includes(expectedCommit) || !provenance.includes("45-row") || !provenance.includes("MIT")) {
    throw new Error("OpenCode provenance record is incomplete")
  }
  return { rows: manifest.rows.length, take: manifest.rows.length - adapted.size, adapt: adapted.size }
}

const entry = process.argv[1]
if (entry && path.basename(entry) === "check-provider-runtime-custody.mjs" && pathToFileURL(entry).href === import.meta.url) {
  const result = checkProviderRuntimeCustody()
  process.stdout.write(`provider runtime custody ok: ${result.rows} rows (${result.take} TAKE, ${result.adapt} ADAPT)\n`)
}
