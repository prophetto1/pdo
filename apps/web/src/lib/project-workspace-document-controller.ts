import type { WorkspaceFilePayload } from '@/lib/workspace-api'

export type WorkspaceMutationErrorShape = {
  code: string
  message: string
  current_revision?: string
  recovery_id?: string
}

export type WorkspaceDocumentBuffer = {
  authorityKey: string
  path: string
  base: string
  baseRevision: string
  draft: string
  dirty: boolean
  diskChanged: boolean
  saveRequest: { id: number; snapshot: string; expectedRevision: string } | null
  conflictSnapshot: WorkspaceFilePayload | null
  error: WorkspaceMutationErrorShape | null
}

export type WorkspaceSaveAllResult = {
  failingPath?: string
  ok: boolean
}

type Listener = () => void

export type WorkspaceDisposableModel = {
  dispose: () => void
  isDisposed: () => boolean
}

function bufferKey(authorityKey: string, path: string) {
  return `${authorityKey}\u0000${path}`
}

export class ProjectWorkspaceDocumentController {
  private readonly buffers = new Map<string, WorkspaceDocumentBuffer>()
  private readonly listeners = new Set<Listener>()
  private readonly models = new Map<string, WorkspaceDisposableModel>()
  private nextSaveRequestId = 1

  subscribe = (listener: Listener) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  private emit() {
    for (const listener of this.listeners) listener()
  }

  getBuffer(authorityKey: string, path: string) {
    return this.buffers.get(bufferKey(authorityKey, path)) ?? null
  }

  registerModel(
    authorityKey: string,
    path: string,
    model: WorkspaceDisposableModel,
  ) {
    const key = bufferKey(authorityKey, path)
    const current = this.models.get(key)
    if (current === model) return
    if (current && !current.isDisposed()) current.dispose()
    this.models.set(key, model)
  }

  private disposeModel(authorityKey: string, path: string) {
    const key = bufferKey(authorityKey, path)
    const model = this.models.get(key)
    this.models.delete(key)
    if (model && !model.isDisposed()) model.dispose()
  }

  listBuffers(authorityKey?: string) {
    return [...this.buffers.values()]
      .filter((buffer) => !authorityKey || buffer.authorityKey === authorityKey)
      .sort((left, right) => left.path.localeCompare(right.path))
  }

  dirtyBuffers(authorityKey?: string) {
    return this.listBuffers(authorityKey).filter((buffer) => buffer.dirty)
  }

  hasDirty(authorityKey?: string) {
    return this.dirtyBuffers(authorityKey).length > 0
  }

  seed(authorityKey: string, payload: WorkspaceFilePayload) {
    const key = bufferKey(authorityKey, payload.path)
    const current = this.buffers.get(key)
    if (!current) {
      const buffer: WorkspaceDocumentBuffer = {
        authorityKey,
        base: payload.content,
        baseRevision: payload.revision,
        conflictSnapshot: null,
        dirty: false,
        diskChanged: false,
        draft: payload.content,
        error: null,
        path: payload.path,
        saveRequest: null,
      }
      this.buffers.set(key, buffer)
      this.emit()
      return buffer
    }
    if (payload.revision === current.baseRevision) {
      if (current.diskChanged || current.conflictSnapshot) {
        const buffer = { ...current, conflictSnapshot: null, diskChanged: false }
        this.buffers.set(key, buffer)
        this.emit()
        return buffer
      }
      return current
    }
    if (current.dirty || current.saveRequest) {
      const buffer = {
        ...current,
        conflictSnapshot: payload,
        diskChanged: true,
      }
      this.buffers.set(key, buffer)
      this.emit()
      return buffer
    }
    const buffer: WorkspaceDocumentBuffer = {
      ...current,
      base: payload.content,
      baseRevision: payload.revision,
      conflictSnapshot: null,
      dirty: false,
      diskChanged: false,
      draft: payload.content,
      error: null,
    }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  edit(authorityKey: string, path: string, draft: string) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current || current.draft === draft) return current ?? null
    const buffer = { ...current, dirty: draft !== current.base, draft, error: null }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  beginSave(authorityKey: string, path: string, expectedRevision?: string) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current || !current.dirty || current.saveRequest) return null
    const request = {
      expectedRevision: expectedRevision ?? current.baseRevision,
      id: this.nextSaveRequestId++,
      snapshot: current.draft,
    }
    this.buffers.set(key, { ...current, error: null, saveRequest: request })
    this.emit()
    return request
  }

  settleSaveSuccess(
    authorityKey: string,
    path: string,
    requestId: number,
    payload: WorkspaceFilePayload,
  ) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current || current.saveRequest?.id !== requestId) return current ?? null
    const sentSnapshot = current.saveRequest.snapshot
    const conflictSnapshot = current.conflictSnapshot?.revision !== payload.revision
      ? current.conflictSnapshot
      : null
    const buffer: WorkspaceDocumentBuffer = {
      ...current,
      base: sentSnapshot,
      baseRevision: payload.revision,
      conflictSnapshot,
      dirty: current.draft !== sentSnapshot,
      diskChanged: Boolean(conflictSnapshot),
      error: null,
      saveRequest: null,
    }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  settleSaveError(
    authorityKey: string,
    path: string,
    requestId: number,
    error: WorkspaceMutationErrorShape,
    conflictSnapshot: WorkspaceFilePayload | null = null,
  ) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current || current.saveRequest?.id !== requestId) return current ?? null
    const conflict = error.code === 'workspace_revision_conflict'
    const buffer: WorkspaceDocumentBuffer = {
      ...current,
      conflictSnapshot: conflictSnapshot ?? current.conflictSnapshot,
      dirty: true,
      diskChanged: conflict || current.diskChanged,
      error,
      saveRequest: null,
    }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  setConflictSnapshot(
    authorityKey: string,
    path: string,
    snapshot: WorkspaceFilePayload,
  ) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current) return null
    const buffer = { ...current, conflictSnapshot: snapshot, diskChanged: true }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  revertToConflict(authorityKey: string, path: string) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    const snapshot = current?.conflictSnapshot
    if (!current || !snapshot) return null
    const buffer: WorkspaceDocumentBuffer = {
      ...current,
      base: snapshot.content,
      baseRevision: snapshot.revision,
      conflictSnapshot: null,
      dirty: false,
      diskChanged: false,
      draft: snapshot.content,
      error: null,
      saveRequest: null,
    }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  discard(authorityKey: string, path: string) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current) return null
    const buffer: WorkspaceDocumentBuffer = {
      ...current,
      conflictSnapshot: null,
      dirty: false,
      diskChanged: false,
      draft: current.base,
      error: null,
      saveRequest: null,
    }
    this.buffers.set(key, buffer)
    this.emit()
    return buffer
  }

  discardAll(authorityKey: string) {
    for (const buffer of this.dirtyBuffers(authorityKey)) {
      this.discard(authorityKey, buffer.path)
    }
  }

  async saveAll(
    authorityKey: string,
    save: (buffer: WorkspaceDocumentBuffer) => Promise<boolean>,
  ): Promise<WorkspaceSaveAllResult> {
    const paths = this.dirtyBuffers(authorityKey).map((buffer) => buffer.path)
    for (const path of paths) {
      const buffer = this.getBuffer(authorityKey, path)
      if (!buffer?.dirty) continue
      const saved = await save(buffer)
      const settled = this.getBuffer(authorityKey, path)
      if (!saved || settled?.dirty || settled?.saveRequest) {
        return { failingPath: path, ok: false }
      }
    }
    return { ok: true }
  }

  disposeDocument(authorityKey: string, path: string, force = false) {
    const key = bufferKey(authorityKey, path)
    const current = this.buffers.get(key)
    if (!current || (!force && (current.dirty || current.saveRequest))) return false
    this.buffers.delete(key)
    this.disposeModel(authorityKey, path)
    this.emit()
    return true
  }

  dispose(authorityKey?: string) {
    let changed = false
    for (const [key, buffer] of this.buffers) {
      if (!authorityKey || buffer.authorityKey === authorityKey) {
        this.buffers.delete(key)
        this.disposeModel(buffer.authorityKey, buffer.path)
        changed = true
      }
    }
    const authorityPrefix = authorityKey ? `${authorityKey}\u0000` : null
    for (const [key, model] of this.models) {
      if (!authorityPrefix || key.startsWith(authorityPrefix)) {
        this.models.delete(key)
        if (!model.isDisposed()) model.dispose()
      }
    }
    if (changed) this.emit()
  }
}
