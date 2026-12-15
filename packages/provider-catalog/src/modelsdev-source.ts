import {createHash} from "node:crypto"
import {lstatSync, readFileSync, realpathSync} from "node:fs"
import path from "node:path"
import {z} from "zod"

const ModelsDevPathRecordSchema = z.strictObject({
  path_b64url: z.string().min(1),
  mode: z.enum(["100644", "100755", "120000"]),
  object_id: z.string().regex(/^[a-f0-9]{40}$/u),
  sha256: z.string().regex(/^[a-f0-9]{64}$/u),
  size: z.number().int().nonnegative(),
  symlink_target_b64url: z.string().min(1).optional(),
})

export type ModelsDevPathRecord = z.infer<typeof ModelsDevPathRecordSchema>

export class ModelsDevLogicalTargetMissingError extends Error {
  readonly requestedPath: string
  readonly missingPath: string

  constructor(requestedPath: string, missingPath: string) {
    super(`Models.dev logical target is missing: ${missingPath} (requested by ${requestedPath})`)
    this.name = "ModelsDevLogicalTargetMissingError"
    this.requestedPath = requestedPath
    this.missingPath = missingPath
  }
}

export interface ModelsDevSource {
  readonly records: readonly ModelsDevPathRecord[]
  readonly providerPaths: readonly string[]
  readonly providerModelPaths: readonly string[]
  readonly baseModelPaths: readonly string[]
  readonly logicalPath: (record: ModelsDevPathRecord) => string
  readonly readBlob: (record: ModelsDevPathRecord) => Buffer
  readonly resolveText: (logicalPath: string) => string
  readonly verifyAllBlobs: () => void
  readonly isWindowsIncompatible: (record: ModelsDevPathRecord) => boolean
}

function decodeBase64Url(value: string, label: string): Buffer {
  let decoded: Buffer
  try {
    decoded = Buffer.from(value, "base64url")
  } catch {
    throw new Error(`${label} is not valid base64url`)
  }
  if (!decoded.length || decoded.toString("base64url") !== value) {
    throw new Error(`${label} is not canonical base64url`)
  }
  return decoded
}

function decodeUtf8(bytes: Buffer, label: string): string {
  try {
    return new TextDecoder("utf-8", {fatal: true}).decode(bytes)
  } catch {
    throw new Error(`${label} is not valid UTF-8`)
  }
}

function assertLogicalPath(logicalPath: string): void {
  if (
    !logicalPath ||
    logicalPath.includes("\\") ||
    path.posix.isAbsolute(logicalPath) ||
    path.posix.normalize(logicalPath) !== logicalPath ||
    logicalPath.split("/").some((component) => !component || component === "." || component === "..")
  ) {
    throw new Error(`unsafe Models.dev logical path: ${logicalPath}`)
  }
}

function hash(content: Buffer): string {
  return createHash("sha256").update(content).digest("hex")
}

function pointerTarget(content: Buffer): string | null {
  const text = decodeUtf8(content, "pointer content").replace(/\r\n/gu, "\n").trim()
  if (!text || text.includes("\n") || text.includes("=") || !text.endsWith(".toml")) return null
  return text
}

function resolveTarget(from: string, target: string): string {
  if (!target || target.includes("\\") || path.posix.isAbsolute(target) || /^[a-zA-Z]:/u.test(target)) {
    throw new Error(`absolute or invalid Models.dev link target: ${from} -> ${target}`)
  }
  const resolved = path.posix.normalize(path.posix.join(path.posix.dirname(from), target))
  if (resolved === ".." || resolved.startsWith("../")) {
    throw new Error(`Models.dev link target escapes source root: ${from} -> ${target}`)
  }
  assertLogicalPath(resolved)
  return resolved
}

export function isWindowsIncompatibleLogicalPath(logicalPath: string): boolean {
  const reserved = /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/iu
  return logicalPath.split("/").some(
    (component) =>
      /[<>:"\\|?*]/u.test(component) ||
      /[. ]$/u.test(component) ||
      reserved.test(component),
  )
}

function parseModelsDevPathManifest(textValue: string): ModelsDevPathRecord[] {
  const text = textValue.replace(/\r\n/gu, "\n")
  if (!text.endsWith("\n")) throw new Error("Models.dev paths manifest must end with LF")
  return text
    .slice(0, -1)
    .split("\n")
    .filter(Boolean)
    .map((line, index) => {
      try {
        return ModelsDevPathRecordSchema.parse(JSON.parse(line))
      } catch (error) {
        throw new Error(`invalid Models.dev paths manifest line ${index + 1}: ${String(error)}`)
      }
    })
}

export function readModelsDevPathManifest(manifestPath: string): ModelsDevPathRecord[] {
  return parseModelsDevPathManifest(readFileSync(manifestPath, "utf8"))
}

function comparablePath(value: string): string {
  const resolved = path.resolve(value)
  return process.platform === "win32" ? resolved.toLowerCase() : resolved
}

function isContained(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate)
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative))
}

function safeCustodyReader(custodyRoot: string): (filePath: string) => Buffer {
  const root = path.resolve(custodyRoot)
  const rootStat = lstatSync(root)
  if (!rootStat.isDirectory() || rootStat.isSymbolicLink()) {
    throw new Error(`Models.dev custody root must be a regular directory: ${root}`)
  }
  const realRoot = realpathSync.native(root)
  if (comparablePath(realRoot) !== comparablePath(root)) {
    throw new Error(`Models.dev custody root is redirected through a filesystem link: ${root}`)
  }
  const verifiedDirectories = new Set([comparablePath(root)])
  const verifyDirectory = (directory: string): void => {
    const resolved = path.resolve(directory)
    if (!isContained(root, resolved)) throw new Error(`Models.dev custody path escapes root: ${resolved}`)
    const identity = comparablePath(resolved)
    if (verifiedDirectories.has(identity)) return
    verifyDirectory(path.dirname(resolved))
    const stat = lstatSync(resolved)
    if (!stat.isDirectory() || stat.isSymbolicLink()) {
      throw new Error(`Models.dev custody path is a link or non-regular directory: ${resolved}`)
    }
    const real = realpathSync.native(resolved)
    if (!isContained(realRoot, real) || comparablePath(real) !== identity) {
      throw new Error(`Models.dev custody directory is redirected: ${resolved}`)
    }
    verifiedDirectories.add(identity)
  }
  return (filePath: string): Buffer => {
    const resolved = path.resolve(filePath)
    if (!isContained(root, resolved)) throw new Error(`Models.dev custody file escapes root: ${resolved}`)
    verifyDirectory(path.dirname(resolved))
    const stat = lstatSync(resolved)
    if (!stat.isFile() || stat.isSymbolicLink()) {
      throw new Error(`Models.dev custody file is a link or non-regular file: ${resolved}`)
    }
    return readFileSync(resolved)
  }
}

export function createModelsDevSource(
  inputRecords: readonly ModelsDevPathRecord[],
  blobReader: (sha256: string) => Buffer,
): ModelsDevSource {
  const records = inputRecords.map((record) => ModelsDevPathRecordSchema.parse(record))
  const pathByRecord = new Map<ModelsDevPathRecord, string>()
  const recordByPath = new Map<string, ModelsDevPathRecord>()
  const contentByHash = new Map<string, Buffer>()
  let previousPathBytes: Buffer | null = null

  for (const record of records) {
    const pathBytes = decodeBase64Url(record.path_b64url, "path_b64url")
    const logicalPath = decodeUtf8(pathBytes, "Models.dev path")
    assertLogicalPath(logicalPath)
    if (previousPathBytes !== null && Buffer.compare(previousPathBytes, pathBytes) >= 0) {
      throw new Error(`duplicate or unsorted Models.dev path: ${logicalPath}`)
    }
    previousPathBytes = pathBytes
    if (recordByPath.has(logicalPath)) throw new Error(`duplicate Models.dev path: ${logicalPath}`)

    const content = contentByHash.get(record.sha256) ?? blobReader(record.sha256)
    if (!Buffer.isBuffer(content)) throw new Error(`blob reader returned no bytes: ${record.sha256}`)
    if (content.length !== record.size || hash(content) !== record.sha256) {
      throw new Error(`Models.dev blob size/hash mismatch: ${logicalPath}`)
    }
    contentByHash.set(record.sha256, content)

    if (record.mode === "120000") {
      if (record.symlink_target_b64url === undefined) {
        throw new Error(`symlink record is missing target metadata: ${logicalPath}`)
      }
      const target = decodeBase64Url(record.symlink_target_b64url, "symlink_target_b64url")
      if (!target.equals(content)) throw new Error(`symlink target metadata mismatch: ${logicalPath}`)
    } else if (record.symlink_target_b64url !== undefined) {
      throw new Error(`non-symlink record has symlink metadata: ${logicalPath}`)
    }

    pathByRecord.set(record, logicalPath)
    recordByPath.set(logicalPath, record)
  }

  const logicalPath = (record: ModelsDevPathRecord): string => {
    const value = pathByRecord.get(record)
    if (value === undefined) throw new Error("record is not owned by this Models.dev source")
    return value
  }

  const readBlob = (record: ModelsDevPathRecord): Buffer => {
    const content = contentByHash.get(record.sha256)
    if (content === undefined) throw new Error(`missing verified Models.dev blob: ${record.sha256}`)
    return Buffer.from(content)
  }

  const resolveText = (requestedPath: string): string => {
    const visited = new Set<string>()
    let currentPath = requestedPath
    for (let depth = 0; depth < 64; depth += 1) {
      if (visited.has(currentPath)) throw new Error(`Models.dev logical link cycle: ${[...visited, currentPath].join(" -> ")}`)
      visited.add(currentPath)
      const record = recordByPath.get(currentPath)
      if (record === undefined) throw new ModelsDevLogicalTargetMissingError(requestedPath, currentPath)
      const content = readBlob(record)
      const target = record.mode === "120000"
        ? decodeUtf8(content, `symlink target ${currentPath}`)
        : pointerTarget(content)
      if (target === null) return decodeUtf8(content, `TOML source ${currentPath}`)
      currentPath = resolveTarget(currentPath, target)
    }
    throw new Error(`Models.dev logical link depth exceeded: ${requestedPath}`)
  }

  const providerPaths = [...recordByPath.keys()].filter((candidate) =>
    /^providers\/[^/]+\/provider\.toml$/u.test(candidate),
  )
  const providerModelPaths = [...recordByPath.keys()].filter((candidate) =>
    /^providers\/[^/]+\/models\/.*\.toml$/u.test(candidate),
  )
  const baseModelPaths = [...recordByPath.keys()].filter((candidate) =>
    /^models\/.*\.toml$/u.test(candidate),
  )

  return {
    records,
    providerPaths,
    providerModelPaths,
    baseModelPaths,
    logicalPath,
    readBlob,
    resolveText,
    verifyAllBlobs: () => {
      for (const record of records) readBlob(record)
    },
    isWindowsIncompatible: (record) => isWindowsIncompatibleLogicalPath(logicalPath(record)),
  }
}

export function loadModelsDevSource(custodyRoot: string): ModelsDevSource {
  const readSafeFile = safeCustodyReader(custodyRoot)
  const manifestPath = path.join(custodyRoot, "source", "paths.jsonl")
  const records = parseModelsDevPathManifest(readSafeFile(manifestPath).toString("utf8"))
  const blobRoot = path.resolve(custodyRoot, "source", "blobs", "sha256")
  return createModelsDevSource(records, (sha256) => {
    if (!/^[a-f0-9]{64}$/u.test(sha256)) throw new Error(`invalid Models.dev content hash: ${sha256}`)
    const destination = path.resolve(blobRoot, sha256.slice(0, 2), sha256)
    const relative = path.relative(blobRoot, destination)
    if (relative.startsWith("..") || path.isAbsolute(relative)) {
      throw new Error(`Models.dev blob path escapes custody root: ${sha256}`)
    }
    return readSafeFile(destination)
  })
}
