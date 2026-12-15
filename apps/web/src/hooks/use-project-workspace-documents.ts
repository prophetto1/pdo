import { useEffect, useSyncExternalStore } from 'react'

import {
  type ProjectWorkspaceDocumentController,
  type WorkspaceDocumentBuffer,
} from '@/lib/project-workspace-document-controller'
import type { WorkspaceFilePayload } from '@/lib/workspace-api'

export function useProjectWorkspaceDocument(
  controller: ProjectWorkspaceDocumentController,
  authorityKey: string,
  path: string,
  seed?: WorkspaceFilePayload,
): WorkspaceDocumentBuffer | null {
  useEffect(() => {
    if (seed) controller.seed(authorityKey, seed)
  }, [authorityKey, controller, path, seed])

  return useSyncExternalStore(
    controller.subscribe,
    () => controller.getBuffer(authorityKey, path),
    () => controller.getBuffer(authorityKey, path),
  )
}

export function useProjectWorkspaceDirtyGuard(
  controller: ProjectWorkspaceDocumentController,
) {
  const dirty = useSyncExternalStore(
    controller.subscribe,
    () => controller.hasDirty(),
    () => false,
  )
  useEffect(() => {
    if (!dirty) return
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!controller.hasDirty()) return
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload)
    }
  }, [controller, dirty])
}
