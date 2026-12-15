export type ProjectWorkspaceImportFile = File & {
  webkitRelativePath?: string
}

export type ProjectWorkspaceImportItem = {
  file: ProjectWorkspaceImportFile
  id: string
  status: 'queued' | 'adding' | 'completed' | 'failed'
  error: string | null
}

export type ProjectWorkspaceImportQueueSnapshot = {
  items: readonly ProjectWorkspaceImportItem[]
  running: boolean
  completed: number
  failed: number
  remaining: number
  current: number | null
  total: number
}

export type ProjectWorkspaceImportRunner = (
  file: ProjectWorkspaceImportFile,
  signal: AbortSignal,
) => Promise<unknown>

export class ProjectWorkspaceImportQueueError extends Error {
  readonly code: 'file-count' | 'file-size' | 'directory'

  constructor(
    message: string,
    code: 'file-count' | 'file-size' | 'directory',
  ) {
    super(message)
    this.name = 'ProjectWorkspaceImportQueueError'
    this.code = code
  }
}

const listeners = new WeakMap<ProjectWorkspaceImportQueue, Set<() => void>>()

export class ProjectWorkspaceImportQueue {
  readonly maxFileBytes: number
  readonly maxFiles: number
  private items: ProjectWorkspaceImportItem[] = []
  private running = false
  private activeAbort: AbortController | null = null
  private runGeneration = 0
  private snapshot: ProjectWorkspaceImportQueueSnapshot

  constructor(
    maxFileBytes: number,
    maxFiles = 100,
  ) {
    this.maxFileBytes = maxFileBytes
    this.maxFiles = maxFiles
    listeners.set(this, new Set())
    this.snapshot = this.computeSnapshot()
  }

  subscribe = (listener: () => void) => {
    listeners.get(this)?.add(listener)
    return () => listeners.get(this)?.delete(listener)
  }

  private computeSnapshot(): ProjectWorkspaceImportQueueSnapshot {
    const current = this.items.findIndex((item) => item.status === 'adding')
    return {
      completed: this.items.filter((item) => item.status === 'completed').length,
      current: current >= 0 ? current : null,
      failed: this.items.filter((item) => item.status === 'failed').length,
      items: this.items,
      remaining: this.items.filter((item) => item.status === 'queued').length,
      running: this.running,
      total: this.items.length,
    }
  }

  getSnapshot = () => this.snapshot

  private emit() {
    this.snapshot = this.computeSnapshot()
    for (const listener of listeners.get(this) ?? []) listener()
  }

  load(files: readonly ProjectWorkspaceImportFile[]) {
    if (files.length > this.maxFiles) {
      throw new ProjectWorkspaceImportQueueError(
        `Add Files accepts at most ${this.maxFiles} files at a time.`,
        'file-count',
      )
    }
    for (const file of files) {
      if (file.webkitRelativePath) {
        throw new ProjectWorkspaceImportQueueError(
          'Folder and directory imports are not supported.',
          'directory',
        )
      }
      if (file.size > this.maxFileBytes) {
        throw new ProjectWorkspaceImportQueueError(
          `${file.name} is larger than the Add Files limit.`,
          'file-size',
        )
      }
    }
    this.runGeneration += 1
    this.activeAbort?.abort()
    this.activeAbort = null
    this.items = files.map((file, index) => ({
      error: null,
      file,
      id: `${index}:${file.name}:${file.size}:${file.lastModified}`,
      status: 'queued',
    }))
    this.running = false
    this.emit()
  }

  async run(runner: ProjectWorkspaceImportRunner) {
    if (this.running) return
    const generation = ++this.runGeneration
    this.running = true
    this.emit()
    try {
      for (let index = 0; index < this.items.length; index += 1) {
        const item = this.items[index]
        if (item.status !== 'queued') continue
        const abort = new AbortController()
        this.activeAbort = abort
        this.items = this.items.map((candidate, candidateIndex) => (
          candidateIndex === index
            ? { ...candidate, error: null, status: 'adding' }
            : candidate
        ))
        this.emit()
        try {
          await runner(item.file, abort.signal)
        } catch (error) {
          if (generation !== this.runGeneration) return
          const message = abort.signal.aborted
            ? 'Cancelled.'
            : error instanceof Error
              ? error.message
              : 'The file could not be added.'
          this.items = this.items.map((candidate, candidateIndex) => (
            candidateIndex === index
              ? { ...candidate, error: message, status: 'failed' }
              : candidate
          ))
          this.emit()
          return
        } finally {
          if (this.activeAbort === abort) this.activeAbort = null
        }
        if (generation !== this.runGeneration) return
        this.items = this.items.map((candidate, candidateIndex) => (
          candidateIndex === index
            ? { ...candidate, error: null, status: 'completed' }
            : candidate
        ))
        this.emit()
      }
    } finally {
      if (generation === this.runGeneration) {
        this.running = false
        this.activeAbort = null
        this.emit()
      }
    }
  }

  retryRemaining(runner: ProjectWorkspaceImportRunner) {
    this.items = this.items.map((item) => (
      item.status === 'failed'
        ? { ...item, error: null, status: 'queued' }
        : item
    ))
    this.emit()
    return this.run(runner)
  }

  cancelCurrent() {
    if (!this.activeAbort) return
    this.activeAbort.abort()
  }

  reset() {
    this.runGeneration += 1
    this.activeAbort?.abort()
    this.activeAbort = null
    this.items = []
    this.running = false
    this.emit()
  }
}
