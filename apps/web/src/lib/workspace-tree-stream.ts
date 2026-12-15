/** Versioned, dependency-light decoder for the scoped repository tree response. */
export type WorkspaceTreeSnapshot = {
  repository_public_id: string
  repository_attachment_public_id: string
  root: string
  files: string[]
  directories: string[]
  truncated: boolean
}
export type WorkspaceTreeProgress = { tree: WorkspaceTreeSnapshot; complete: boolean }
export class WorkspaceTreeProtocolError extends Error {
  readonly code: string
  constructor(message: string, code = 'workspace_tree_invalid') {
    super(message)
    this.name = 'WorkspaceTreeProtocolError'
    this.code = code
  }
}
type Options = { signal?: AbortSignal; onProgress?: (value: WorkspaceTreeProgress) => void }
const invalid = (message: string): never => { throw new WorkspaceTreeProtocolError(message) }
const paths = (value: unknown): string[] => {
  if (!Array.isArray(value) || value.some(p => typeof p !== 'string' || !p || /[\\:\0]/.test(p)
    || p.startsWith('/') || p.startsWith('~') || p.split('/').some(part => !part || part === '.' || part === '..' || part.toLowerCase() === '.git'))) {
    return invalid('Invalid repository path in tree response.')
  }
  return value as string[]
}
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid('Invalid tree response.')
  return value as Record<string, unknown>
}
function identity(value: Record<string, unknown>) {
  for (const key of ['repository_public_id', 'repository_attachment_public_id', 'root']) {
    if (typeof value[key] !== 'string' || !(value[key] as string)) return invalid('Missing repository identity in tree response.')
  }
  return { repository_public_id: value.repository_public_id as string,
    repository_attachment_public_id: value.repository_attachment_public_id as string, root: value.root as string }
}
const codePointOrder = (a: string, b: string) => {
  const left = Array.from(a, c => c.codePointAt(0)!)
  const right = Array.from(b, c => c.codePointAt(0)!)
  for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
    if (left[index] !== right[index]) return left[index] - right[index]
  }
  return left.length - right.length
}

export async function readWorkspaceTreeResponse(response: Response, options: Options = {}): Promise<WorkspaceTreeSnapshot> {
  const { signal, onProgress } = options
  signal?.throwIfAborted()
  if (!response.headers.get('content-type')?.toLowerCase().includes('application/x-ndjson')) {
    const value = object(await response.json())
    signal?.throwIfAborted()
    if (typeof value.truncated !== 'boolean') return invalid('Missing tree completeness state.')
    const tree = { ...identity(value), files: paths(value.files), directories: paths(value.directories), truncated: value.truncated }
    onProgress?.({ tree, complete: !tree.truncated })
    return tree
  }
  if (!response.body) return invalid('Missing repository tree stream.')
  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  const files = new Set<string>(); const directories = new Set<string>()
  const sortKeys = new Map<string, string>()
  let binding: ReturnType<typeof identity> | null = null
  let sequence = 0; let complete = false; let pending = ''
  const abort = () => { void reader.cancel().catch(() => {}) }
  signal?.addEventListener('abort', abort, { once: true })
  const snapshot = (): WorkspaceTreeSnapshot => ({ ...binding!, files: [...files], directories: [...directories], truncated: false })
  const accept = (line: string) => {
    signal?.throwIfAborted()
    let parsed: unknown
    try { parsed = JSON.parse(line) } catch { return invalid('Invalid tree frame JSON.') }
    const value = object(parsed)
    if (complete || value.protocol !== 'pdo.workspace.tree.v1' || value.sequence !== sequence++) {
      return invalid('Invalid repository tree frame sequence or protocol.')
    }
    const next = identity(value)
    if (binding && (next.repository_public_id !== binding.repository_public_id
      || next.repository_attachment_public_id !== binding.repository_attachment_public_id || next.root !== binding.root)) {
      return invalid('Repository attachment identity changed within tree response.')
    }
    binding = next
    if (value.kind === 'error') {
      const error = object(value.error)
      throw new WorkspaceTreeProtocolError(typeof error.message === 'string' ? error.message : 'Repository enumeration failed.',
        typeof error.code === 'string' ? error.code : 'workspace_tree_failed')
    }
    if (value.kind !== 'page' && value.kind !== 'complete') return invalid('Invalid repository tree frame kind.')
    const nextFiles = paths(value.files); const nextDirectories = paths(value.directories)
    if (nextFiles.length + nextDirectories.length > 128) return invalid('Repository tree page exceeds its bound.')
    if (value.kind === 'complete' && (nextFiles.length || nextDirectories.length)) return invalid('Completion frame must not contain another page.')
    const keys = object(value.sort_keys)
    const pagePaths = [...nextFiles, ...nextDirectories]
    if (Object.keys(keys).length !== pagePaths.length || pagePaths.some(path => typeof keys[path] !== 'string')) {
      return invalid('Missing repository ordering keys in tree page.')
    }
    for (const path of pagePaths) sortKeys.set(path, keys[path] as string)
    for (const path of nextFiles) {
      if (files.has(path) || directories.has(path)) return invalid('Duplicate repository path in tree pages.')
      files.add(path)
    }
    for (const path of nextDirectories) {
      if (directories.has(path) || files.has(path)) return invalid('Duplicate repository path in tree pages.')
      directories.add(path)
    }
    if (value.file_count !== files.size || value.directory_count !== directories.size) return invalid('Tree cumulative counts do not match its rows.')
    complete = value.kind === 'complete'
    onProgress?.({ tree: snapshot(), complete })
  }
  try {
    while (true) {
      signal?.throwIfAborted()
      const next = await reader.read()
      signal?.throwIfAborted()
      pending += next.done ? decoder.decode() : decoder.decode(next.value, { stream: true })
      if (pending.length > 16 * 1024 * 1024) return invalid('Repository tree frame is too large.')
      let newline: number
      while ((newline = pending.indexOf('\n')) >= 0) {
        const line = pending.slice(0, newline); pending = pending.slice(newline + 1)
        if (line.trim()) accept(line)
      }
      if (next.done) break
    }
    if (pending.trim() || !complete || !binding) return invalid('Repository tree stream ended before a complete result.')
    const tree = snapshot()
    const stablePathOrder = (a: string, b: string) => codePointOrder(sortKeys.get(a)!, sortKeys.get(b)!) || codePointOrder(a, b)
    tree.files.sort(stablePathOrder); tree.directories.sort(stablePathOrder)
    return tree
  } finally {
    signal?.removeEventListener('abort', abort)
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
