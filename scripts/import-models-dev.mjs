#!/usr/bin/env node
import {createHash} from "node:crypto"
import {existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, writeFileSync} from "node:fs"
import path from "node:path"
import {spawnSync} from "node:child_process"

const SELECTED_PATH = /^(?:models\/.*\.toml|providers\/[^/]+\/provider\.toml|providers\/[^/]+\/models\/.*\.toml)$/u
const ALLOWED_MODES = new Set(["100644", "100755", "120000"])
const decoder = new TextDecoder("utf-8", {fatal: true})

function fail(message) {
  throw new Error(`[import-models-dev] ${message}`)
}

function parseArguments(argv) {
  const values = new Map()
  for (let index = 0; index < argv.length; index += 2) {
    const flag = argv[index]
    const value = argv[index + 1]
    if (!flag?.startsWith("--") || value === undefined) fail(`invalid argument near ${flag ?? "<end>"}`)
    values.set(flag.slice(2), value)
  }
  const repo = values.get("repo")
  const commit = values.get("commit")
  const outputRoot = values.get("output-root")
  const mode = values.get("mode") ?? "full"
  if (!repo || !commit || !outputRoot) {
    fail("--repo, --commit, and --output-root are required")
  }
  if (!["inventory", "materialize", "full"].includes(mode)) {
    fail("--mode must be inventory, materialize, or full")
  }
  return {repo: path.resolve(repo), commit, outputRoot: path.resolve(outputRoot), mode}
}

function git(repo, args, options = {}) {
  const result = spawnSync("git", ["-C", repo, ...args], {
    encoding: options.encoding ?? "buffer",
    input: options.input,
    maxBuffer: 512 * 1024 * 1024,
    windowsHide: true,
  })
  if ((result.status ?? 1) !== 0) {
    fail(`git ${args.join(" ")} failed: ${String(result.stderr || "").trim()}`)
  }
  return result.stdout
}

function splitNull(buffer) {
  const records = []
  let start = 0
  for (let index = 0; index < buffer.length; index += 1) {
    if (buffer[index] !== 0) continue
    if (index > start) records.push(buffer.subarray(start, index))
    start = index + 1
  }
  if (start !== buffer.length) fail("git ls-tree output is not NUL terminated")
  return records
}

function decodePath(bytes) {
  try {
    return decoder.decode(bytes)
  } catch {
    fail(`path is not valid UTF-8: ${bytes.toString("base64url")}`)
  }
}

function validateLogicalPath(logicalPath) {
  if (
    !logicalPath ||
    logicalPath.includes("\\") ||
    path.posix.isAbsolute(logicalPath) ||
    path.posix.normalize(logicalPath) !== logicalPath ||
    logicalPath.split("/").some((component) => !component || component === "." || component === "..")
  ) {
    fail(`unsafe logical path: ${logicalPath}`)
  }
}

function readSelectedTree(repo, commit) {
  const output = git(repo, ["ls-tree", "-rz", "--full-tree", commit, "--", "models", "providers"])
  const selected = []
  for (const row of splitNull(output)) {
    const tab = row.indexOf(9)
    if (tab < 0) fail("malformed git ls-tree row")
    const header = row.subarray(0, tab).toString("ascii").split(" ")
    if (header.length !== 3) fail("malformed git ls-tree header")
    const [mode, type, objectId] = header
    const pathBytes = row.subarray(tab + 1)
    const logicalPath = decodePath(pathBytes)
    if (!SELECTED_PATH.test(logicalPath)) continue
    validateLogicalPath(logicalPath)
    if (!ALLOWED_MODES.has(mode)) fail(`unsupported Git mode ${mode}: ${logicalPath}`)
    if (type !== "blob" || !/^[a-f0-9]{40}$/u.test(objectId)) {
      fail(`expected blob object for ${logicalPath}`)
    }
    selected.push({mode, objectId, pathBytes, logicalPath})
  }
  selected.sort((left, right) => Buffer.compare(left.pathBytes, right.pathBytes))
  const seen = new Set()
  for (const item of selected) {
    const identity = item.pathBytes.toString("base64url")
    if (seen.has(identity)) fail(`duplicate selected path: ${item.logicalPath}`)
    seen.add(identity)
  }
  return selected
}

function readBatch(repo, selected) {
  const input = Buffer.from(`${selected.map((item) => item.objectId).join("\n")}\n`, "ascii")
  const output = git(repo, ["cat-file", "--batch"], {input})
  const contents = []
  let offset = 0
  for (const expected of selected) {
    const newline = output.indexOf(10, offset)
    if (newline < 0) fail(`missing cat-file header for ${expected.logicalPath}`)
    const header = output.subarray(offset, newline).toString("ascii").split(" ")
    if (header.length !== 3) fail(`invalid cat-file header for ${expected.logicalPath}`)
    const [objectId, type, sizeText] = header
    const size = Number.parseInt(sizeText, 10)
    if (objectId !== expected.objectId || type !== "blob" || !Number.isSafeInteger(size) || size < 0) {
      fail(`cat-file object mismatch for ${expected.logicalPath}`)
    }
    const start = newline + 1
    const end = start + size
    if (end >= output.length || output[end] !== 10) fail(`truncated cat-file body for ${expected.logicalPath}`)
    contents.push(Buffer.from(output.subarray(start, end)))
    offset = end + 1
  }
  if (offset !== output.length) fail("unexpected trailing cat-file output")
  return contents
}

function validateSymlinkTarget(item, content) {
  let target
  try {
    target = decoder.decode(content)
  } catch {
    fail(`symlink target is not valid UTF-8: ${item.logicalPath}`)
  }
  if (!target || target.includes("\\") || path.posix.isAbsolute(target) || /^[a-zA-Z]:/u.test(target)) {
    fail(`absolute or invalid symlink target: ${item.logicalPath}`)
  }
  const resolved = path.posix.normalize(path.posix.join(path.posix.dirname(item.logicalPath), target))
  if (resolved === ".." || resolved.startsWith("../")) {
    fail(`symlink target escapes: ${item.logicalPath} -> ${target}`)
  }
  return content.toString("base64url")
}

function buildInventory(repo, commit) {
  const selected = readSelectedTree(repo, commit)
  const contents = readBatch(repo, selected)
  const records = selected.map((item, index) => {
    const content = contents[index]
    if (content === undefined) fail(`missing batch content for ${item.logicalPath}`)
    const sha256 = createHash("sha256").update(content).digest("hex")
    return {
      path_b64url: item.pathBytes.toString("base64url"),
      mode: item.mode,
      object_id: item.objectId,
      sha256,
      size: content.length,
      ...(item.mode === "120000"
        ? {symlink_target_b64url: validateSymlinkTarget(item, content)}
        : {}),
      content,
      logicalPath: item.logicalPath,
    }
  })
  return records
}

function comparablePath(value) {
  const resolved = path.resolve(value)
  return process.platform === "win32" ? resolved.toLowerCase() : resolved
}

function isContained(root, candidate) {
  const relative = path.relative(root, candidate)
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative))
}

function prepareSafeOutputRoot(outputRoot) {
  const parsed = path.parse(outputRoot)
  if (outputRoot === parsed.root || outputRoot.length <= parsed.root.length + 1) {
    fail(`refusing unsafe output root: ${outputRoot}`)
  }
  mkdirSync(outputRoot, {recursive: true})
  const stat = lstatSync(outputRoot)
  if (!stat.isDirectory() || stat.isSymbolicLink()) fail(`output root must be a real directory: ${outputRoot}`)
  const realRoot = realpathSync.native(outputRoot)
  if (comparablePath(realRoot) !== comparablePath(outputRoot)) {
    fail(`output root is redirected through a filesystem link: ${outputRoot}`)
  }
  return {root: outputRoot, realRoot, verifiedDirectories: new Set([comparablePath(outputRoot)])}
}

function ensureSafeDirectory(context, directory) {
  const resolved = path.resolve(directory)
  if (!isContained(context.root, resolved)) fail(`output path escapes root: ${resolved}`)
  const identity = comparablePath(resolved)
  if (context.verifiedDirectories.has(identity)) return
  ensureSafeDirectory(context, path.dirname(resolved))
  if (existsSync(resolved)) {
    const stat = lstatSync(resolved)
    if (!stat.isDirectory() || stat.isSymbolicLink()) {
      fail(`output directory is a filesystem link or non-directory: ${resolved}`)
    }
  } else {
    mkdirSync(resolved)
  }
  const real = realpathSync.native(resolved)
  if (!isContained(context.realRoot, real) || comparablePath(real) !== identity) {
    fail(`output directory is redirected outside its lexical path: ${resolved}`)
  }
  context.verifiedDirectories.add(identity)
}

function readSafeExisting(context, destination) {
  const resolved = path.resolve(destination)
  if (!isContained(context.root, resolved)) fail(`output file escapes root: ${resolved}`)
  ensureSafeDirectory(context, path.dirname(resolved))
  if (!existsSync(resolved)) return null
  const stat = lstatSync(resolved)
  if (!stat.isFile() || stat.isSymbolicLink()) fail(`output file is a link or non-regular file: ${resolved}`)
  const real = realpathSync.native(resolved)
  if (!isContained(context.realRoot, real) || comparablePath(real) !== comparablePath(resolved)) {
    fail(`output file is redirected outside its lexical path: ${resolved}`)
  }
  return readFileSync(resolved)
}

function writeExact(context, destination, content) {
  const existing = readSafeExisting(context, destination)
  if (existing !== null) {
    if (!existing.equals(content)) fail(`existing output differs: ${destination}`)
    return
  }
  try {
    writeFileSync(destination, content, {flag: "wx"})
  } catch (error) {
    fail(`unable to create exact output ${destination}: ${String(error)}`)
  }
}

function manifestBytes(records) {
  const lines = records.map(({content: _content, logicalPath: _logicalPath, ...record}) => JSON.stringify(record))
  return Buffer.from(`${lines.join("\n")}\n`, "utf8")
}

function destinationBlobPaths(records) {
  return [...new Set(records.map((record) => `${record.sha256.slice(0, 2)}/${record.sha256}`))].sort()
}

function main() {
  const options = parseArguments(process.argv.slice(2))
  const output = prepareSafeOutputRoot(options.outputRoot)
  const resolvedCommit = String(git(options.repo, ["rev-parse", `${options.commit}^{commit}`], {encoding: "utf8"})).trim()
  if (resolvedCommit !== options.commit) fail(`commit did not resolve exactly: ${resolvedCommit}`)
  const sourceTree = String(git(options.repo, ["rev-parse", `${options.commit}^{tree}`], {encoding: "utf8"})).trim()
  const records = buildInventory(options.repo, options.commit)
  const manifest = manifestBytes(records)
  const manifestPath = path.join(options.outputRoot, "source", "paths.jsonl")
  const existingManifest = readSafeExisting(output, manifestPath)

  if (options.mode === "materialize") {
    if (existingManifest === null || !existingManifest.equals(manifest)) {
      fail("materialize mode requires an exact pre-existing paths.jsonl inventory")
    }
  } else {
    writeExact(output, manifestPath, manifest)
  }

  if (options.mode !== "inventory") {
    for (const record of records) {
      writeExact(
        output,
        path.join(
          options.outputRoot,
          "source",
          "blobs",
          "sha256",
          record.sha256.slice(0, 2),
          record.sha256,
        ),
        record.content,
      )
    }
  }

  const blobPaths = destinationBlobPaths(records)
  const providerModels = records.filter((record) => /^providers\/[^/]+\/models\/.*\.toml$/u.test(record.logicalPath))
  const summary = {
    schema_version: 1,
    donor_commit: resolvedCommit,
    source_tree: sourceTree,
    path_count: records.length,
    provider_count: records.filter((record) => /^providers\/[^/]+\/provider\.toml$/u.test(record.logicalPath)).length,
    provider_model_count: providerModels.length,
    lab_model_count: records.filter((record) => /^models\/.*\.toml$/u.test(record.logicalPath)).length,
    symlink_count: records.filter((record) => record.mode === "120000").length,
    unique_blob_count: blobPaths.length,
    manifest_sha256: createHash("sha256").update(manifest).digest("hex"),
    destination_paths_sha256: createHash("sha256").update(`${blobPaths.join("\n")}\n`, "utf8").digest("hex"),
    mode: options.mode,
  }
  process.stdout.write(`${JSON.stringify(summary)}\n`)
}

main()
