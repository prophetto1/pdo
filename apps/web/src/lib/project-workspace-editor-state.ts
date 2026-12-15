export type WorkspaceEditorResource = {
  kind: 'changes' | 'file'
  path: string
  repositoryPublicId?: string
  repositoryAttachmentPublicId?: string
}

export type WorkspaceAuthorityScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

export type WorkspaceEditorInput = WorkspaceEditorResource &
  WorkspaceAuthorityScope & {
    authorityKey: string
    id: string
    scopeKey: string
  }

export function workspaceAuthorityKey(
  scope: WorkspaceAuthorityScope & {
    repositoryPublicId?: string
    repositoryAttachmentPublicId?: string
  },
) {
  const parts = [
    scope.organizationPublicId.trim(),
    scope.projectPublicId.trim(),
    scope.sessionHash.trim(),
  ]
  if (scope.repositoryPublicId && scope.repositoryAttachmentPublicId) {
    parts.push(
      scope.repositoryPublicId.trim(),
      scope.repositoryAttachmentPublicId.trim(),
    )
  }
  return parts.join(':')
}

export function normalizeWorkspaceEditorPath(path: string) {
  const slashedPath = path.trim().replace(/\\/g, '/')
  if (!slashedPath || slashedPath.includes('\u0000')) return ''
  if (slashedPath.startsWith('/') || /^[a-zA-Z]:\//.test(slashedPath)) return ''

  const segments: string[] = []
  for (const segment of slashedPath.split('/')) {
    if (!segment || segment === '.') continue
    if (segment === '..') {
      if (segments.length === 0) return ''
      segments.pop()
      continue
    }
    segments.push(segment)
  }
  return segments.join('/')
}

export function createWorkspaceEditorInput({
  authorityKey,
  organizationPublicId,
  projectPublicId,
  resource,
  sessionHash,
}: WorkspaceAuthorityScope & {
  authorityKey: string
  resource: WorkspaceEditorResource
}): WorkspaceEditorInput {
  const path = normalizeWorkspaceEditorPath(resource.path)
  const scopeKey = workspaceAuthorityKey({
    organizationPublicId,
    projectPublicId,
    sessionHash,
  })
  const resolvedAuthorityKey = resource.repositoryPublicId
    && resource.repositoryAttachmentPublicId
    ? workspaceAuthorityKey({
        organizationPublicId,
        projectPublicId,
        repositoryAttachmentPublicId: resource.repositoryAttachmentPublicId,
        repositoryPublicId: resource.repositoryPublicId,
        sessionHash,
      })
    : authorityKey
  return {
    authorityKey: resolvedAuthorityKey,
    id: resource.kind === 'changes'
      ? `${resolvedAuthorityKey}:changes`
      : `${resolvedAuthorityKey}:file:${path}`,
    kind: resource.kind,
    organizationPublicId,
    path,
    projectPublicId,
    repositoryAttachmentPublicId: resource.repositoryAttachmentPublicId,
    repositoryPublicId: resource.repositoryPublicId,
    scopeKey,
    sessionHash,
  }
}
