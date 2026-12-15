import { Editor, type OnMount } from '@monaco-editor/react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  IconDots,
  IconX,
} from '@tabler/icons-react'
import {
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react'

import { IconTooltip } from '@/components/ui/icon-tooltip'
import { WorkspaceConfirmDialog } from '@/components/workbench/WorkspaceDocumentDialogs'
import {
  WorkspacePierreReview,
  WorkspacePierreSingleDiff,
} from '@/components/workbench/WorkspacePierreReview'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useProjectWorkspaceDocument } from '@/hooks/use-project-workspace-documents'
import { useMonacoTheme } from '@/hooks/use-monaco-theme'
import {
  type ProjectWorkspaceDocumentController,
  type WorkspaceDocumentBuffer,
} from '@/lib/project-workspace-document-controller'
import { type WorkspaceEditorInput } from '@/lib/project-workspace-editor-state'
import { PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS, type ProjectWorkspaceWatchCursor } from '@/lib/query-policy'
import {
  getProjectWorkspaceChanges,
  getProjectWorkspaceFile,
  monacoLanguageForPath,
  saveProjectWorkspaceFile,
  type WorkspaceMutationCapabilities,
  type WorkspaceChange,
} from '@/lib/workspace-api'
import { type ClientSessionScope } from '@/lib/session-scope'

function fileName(path: string) {
  return path.split('/').filter(Boolean).at(-1) ?? path
}

function queryErrorMessage(error: unknown) {
  return error instanceof Error ? error.message : 'The workspace resource is unavailable.'
}

function containsBinaryContent(value: string | undefined) {
  return value?.includes('\u0000') ?? false
}

const WORKSPACE_EDITOR_FONT_FAMILY = 'Arial, "Helvetica Neue", sans-serif'

const editorOptions = {
  ariaLabel: 'Workspace file editor',
  automaticLayout: true,
  disableMonospaceOptimizations: true,
  fontFamily: WORKSPACE_EDITOR_FONT_FAMILY,
  fontSize: 12,
  lineDecorationsWidth: 12,
  lineHeight: 18,
  lineNumbersMinChars: 3,
  minimap: { enabled: false },
  padding: { top: 8 },
  scrollBeyondLastLine: false,
  wordWrap: 'on' as const,
}


export function WorkspaceEditorHeader({
  buffer,
  controller,
  input,
  onClose,
  onDiscard,
  onSave,
}: {
  buffer?: WorkspaceDocumentBuffer | null
  controller: ProjectWorkspaceDocumentController
  input: WorkspaceEditorInput
  onClose: () => void
  onDiscard?: () => void
  onSave?: () => void
}) {
  const observedBuffer = useProjectWorkspaceDocument(
    controller,
    input.authorityKey,
    input.path,
  )
  const documentBuffer = buffer ?? observedBuffer
  const label = input.kind === 'changes'
    ? 'Changes'
    : fileName(input.path)

  return (
    <div
      className="flex h-full min-w-0 flex-1 items-center"
      data-testid="workspace-editor-first-row"
    >
      <div className="flex min-w-0 flex-1 items-center gap-1.5 px-2 text-xs text-foreground">
        <span
          className="truncate"
          data-testid="workspace-editor-title"
          title={input.kind === 'changes' ? label : input.path}
        >
          {label}
        </span>
        {documentBuffer?.dirty ? (
          <span
            aria-label="Unsaved changes"
            className="size-1.5 shrink-0 rounded-full bg-amber-400"
            data-testid="workspace-editor-dirty-marker"
          />
        ) : null}
        {documentBuffer?.saveRequest ? (
          <span className="shrink-0 text-[10px] text-muted-foreground">Saving...</span>
        ) : documentBuffer?.diskChanged ? (
          <span className="shrink-0 text-[10px] text-amber-500">Disk changed</span>
        ) : null}
      </div>
      {input.kind === 'file' ? (
        <DropdownMenu>
          <IconTooltip label={`File actions for ${label}`}>
            <DropdownMenuTrigger asChild>
              <button
                aria-label={`File actions for ${label}`}
                className="flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                type="button"
              >
                <IconDots className="size-3.5" />
              </button>
            </DropdownMenuTrigger>
          </IconTooltip>
          <DropdownMenuContent align="end" className="w-40">
            <DropdownMenuItem
              disabled={!documentBuffer?.dirty || Boolean(documentBuffer?.saveRequest)}
              onSelect={() => {
                if (onSave) return onSave()
                window.dispatchEvent(new CustomEvent('pdo:workspace-document-action', {
                  detail: { action: 'save', inputId: input.id },
                }))
              }}
            >
              Save <span className="ml-auto text-[10px] text-muted-foreground">Ctrl+S</span>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              disabled={!documentBuffer?.dirty}
              onSelect={() => {
                if (onDiscard) return onDiscard()
                window.dispatchEvent(new CustomEvent('pdo:workspace-document-action', {
                  detail: { action: 'discard', inputId: input.id },
                }))
              }}
            >
              Discard Changes
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      ) : null}
      <IconTooltip label={`Close ${label}`}>
        <button
          aria-label={`Close ${label}`}
          className="mr-1 flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={onClose}
          type="button"
        >
          <IconX className="size-3" />
        </button>
      </IconTooltip>
    </div>
  )
}



function WorkspaceChangesDocument({
  changes,
  generationKey,
  input,
}: {
  changes: WorkspaceChange[]
  generationKey: string | null
  input: WorkspaceEditorInput
}) {
  const scope = {
    organizationPublicId: input.organizationPublicId,
    projectPublicId: input.projectPublicId,
    sessionHash: input.sessionHash,
  }

  if (changes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center px-4 text-sm text-muted-foreground">
        No changes in the working tree.
      </div>
    )
  }

  if (
    !input.authorityKey
    || !input.repositoryAttachmentPublicId
    || !input.repositoryPublicId
  ) {
    return (
      <div className="flex h-full items-center justify-center px-4 text-sm text-destructive">
        Repository review authority is unavailable.
      </div>
    )
  }

  return (
    <WorkspacePierreReview
      authorityKey={input.authorityKey}
      changes={changes}
      generationKey={generationKey}
      repositoryAttachmentPublicId={input.repositoryAttachmentPublicId}
      repositoryPublicId={input.repositoryPublicId}
      scope={scope}
      selectedPath={input.path}
    />
  )
}

export function WorkspaceEditorContent({
  capabilities,
  controller,
  input,
  onClose,
  onDocumentChange,
  onSaveDocument,
}: {
  capabilities?: WorkspaceMutationCapabilities
  controller: ProjectWorkspaceDocumentController
  input: WorkspaceEditorInput
  onClose: () => void
  onDocumentChange?: () => void
  onSaveDocument?: (
    path: string,
    expectedRevision?: string,
    expectedAuthorityKey?: string,
  ) => Promise<boolean>
}) {
  const queryClient = useQueryClient()
  const monacoTheme = useMonacoTheme()
  const [showConflictDiff, setShowConflictDiff] = useState(false)
  const [confirmAction, setConfirmAction] = useState<'discard' | 'revert' | null>(null)
  const activeScope = {
    organizationPublicId: input.organizationPublicId,
    projectPublicId: input.projectPublicId,
    sessionHash: input.sessionHash,
  }
  const fileQuery = useQuery({
    enabled: input.kind === 'file',
    queryKey: QUERY_KEYS.projectWorkspace.file(activeScope, input.path),
    queryFn: () => getProjectWorkspaceFile(activeScope, input.path),
    refetchOnWindowFocus: false,
  })
  const changesQuery = useQuery({
    enabled: input.kind === 'changes',
    queryKey: QUERY_KEYS.projectWorkspace.changes(activeScope),
    queryFn: () => getProjectWorkspaceChanges(activeScope),
    refetchOnWindowFocus: false,
  })
  const watchCursorQuery = useQuery<ProjectWorkspaceWatchCursor | null>({
    enabled: false,
    queryFn: async () => null,
    queryKey: QUERY_KEYS.projectWorkspace.watchCursor(activeScope),
  })
  const watchCursor = watchCursorQuery.data
  const reviewGenerationKey = !watchCursor
    ? 'initial'
    : watchCursor.state === 'ready'
      && watchCursor.repositoryPublicId === input.repositoryPublicId
      && watchCursor.repositoryAttachmentPublicId === input.repositoryAttachmentPublicId
      ? `${watchCursor.epoch}:${watchCursor.generation}`
      : null
  const activeQuery = input.kind === 'changes' ? changesQuery : fileQuery
  const filePayload = fileQuery.data
    && fileQuery.data.repository_public_id === input.repositoryPublicId
    && fileQuery.data.repository_attachment_public_id === input.repositoryAttachmentPublicId
    ? fileQuery.data
    : undefined
  const buffer = useProjectWorkspaceDocument(
    controller,
    input.authorityKey,
    input.path,
    input.kind === 'file' ? filePayload : undefined,
  )
  const mutationAvailable = capabilities?.mutation.state === 'available'
    && capabilities.repository_public_id === input.repositoryPublicId
    && capabilities.repository_attachment_public_id === input.repositoryAttachmentPublicId

  const parseMutationError = useCallback((error: unknown) => {
    const fallback = {
      code: error instanceof PdoApiError && error.status === 409
        ? 'workspace_revision_conflict'
        : 'workspace_write_failed',
      message: queryErrorMessage(error),
    }
    if (!(error instanceof Error)) return fallback
    try {
      const parsed = JSON.parse(error.message) as { code?: unknown; message?: unknown }
      if (typeof parsed.code === 'string' && typeof parsed.message === 'string') {
        return { code: parsed.code, message: parsed.message }
      }
    } catch {
      // Non-JSON API errors use the safe Error message.
    }
    return fallback
  }, [])

  const save = useCallback(async (expectedRevision?: string) => {
    if (input.kind !== 'file' || !mutationAvailable) return
    if (onSaveDocument) {
      await onSaveDocument(input.path, expectedRevision, input.authorityKey)
      onDocumentChange?.()
      return
    }
    const request = controller.beginSave(input.authorityKey, input.path, expectedRevision)
    if (!request) return
    onDocumentChange?.()
    try {
      const result = await saveProjectWorkspaceFile(activeScope, {
        content: request.snapshot,
        expected_revision: request.expectedRevision,
        path: input.path,
        repository_attachment_public_id: input.repositoryAttachmentPublicId!,
        repository_public_id: input.repositoryPublicId!,
      })
      if (
        result.repository_public_id !== input.repositoryPublicId
        || result.repository_attachment_public_id !== input.repositoryAttachmentPublicId
        || typeof result.revision !== 'string'
        || typeof result.content !== 'string'
        || typeof result.size !== 'number'
      ) {
        throw new Error('The save response did not match the active repository attachment.')
      }
      controller.settleSaveSuccess(input.authorityKey, input.path, request.id, {
        content: result.content,
        path: input.path,
        repository_attachment_public_id: result.repository_attachment_public_id,
        repository_public_id: result.repository_public_id,
        revision: result.revision,
        size: result.size,
      })
      queryClient.setQueryData(
        QUERY_KEYS.projectWorkspace.file(activeScope, input.path),
        result,
      )
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.tree(activeScope) }),
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.projectWorkspace.changes(activeScope) }),
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.projectWorkspace.diffs(activeScope, input.authorityKey),
        }),
      ])
    } catch (error) {
      const shape = parseMutationError(error)
      let conflict = null
      if (shape.code === 'workspace_revision_conflict') {
        try {
          const fresh = await getProjectWorkspaceFile(activeScope, input.path)
          if (
            fresh.repository_public_id === input.repositoryPublicId
            && fresh.repository_attachment_public_id === input.repositoryAttachmentPublicId
          ) conflict = fresh
        } catch {
          // The original conflict remains actionable without a comparison snapshot.
        }
      }
      controller.settleSaveError(
        input.authorityKey,
        input.path,
        request.id,
        shape,
        conflict,
      )
    } finally {
      onDocumentChange?.()
    }
  }, [
    activeScope,
    controller,
    input,
    mutationAvailable,
    onDocumentChange,
    onSaveDocument,
    parseMutationError,
    queryClient,
  ])
  const saveRef = useRef(save)
  useEffect(() => {
    saveRef.current = save
  }, [save])

  const handleEditorMount = useCallback<OnMount>((editor, monaco) => {
    const model = editor.getModel()
    if (model && input.kind === 'file') {
      controller.registerModel(input.authorityKey, input.path, model)
    }
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      void saveRef.current()
    })
  }, [controller, input.authorityKey, input.kind, input.path])

  useEffect(() => {
    const handleDocumentAction = (event: Event) => {
      const detail = (event as CustomEvent<{ action?: string; inputId?: string }>).detail
      if (detail?.inputId !== input.id) return
      if (detail.action === 'save') void save()
      if (detail.action === 'discard') setConfirmAction('discard')
    }
    window.addEventListener('pdo:workspace-document-action', handleDocumentAction)
    return () => window.removeEventListener('pdo:workspace-document-action', handleDocumentAction)
  }, [input.id, save])
  const unsupportedFile = input.kind === 'file'
    && containsBinaryContent(fileQuery.data?.content)

  let editorContent
  if (activeQuery.isLoading) {
    editorContent = (
      <div className="flex h-full items-center justify-center px-4 text-sm text-muted-foreground">
        Loading {input.kind === 'changes' ? 'session changes' : input.path}...
      </div>
    )
  } else if (activeQuery.isError) {
    editorContent = (
      <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
        <div>
          <p className="text-sm font-medium text-foreground">
            Could not open {input.kind === 'changes' ? 'session changes' : input.path}
          </p>
          <p className="mt-1 text-xs text-destructive">
            {queryErrorMessage(activeQuery.error)}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            className="h-7 rounded-md border border-border bg-background px-2.5 text-xs text-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => void activeQuery.refetch()}
            type="button"
          >
            Retry
          </button>
          <button
            className="h-7 rounded-md px-2.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={onClose}
            type="button"
          >
            Close
          </button>
        </div>
      </div>
    )
  } else if (unsupportedFile) {
    editorContent = (
      <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
        <p className="text-sm font-medium text-foreground">Preview unavailable</p>
        <p className="text-xs text-muted-foreground">
          {input.path} contains binary content that cannot be shown in the text editor.
        </p>
      </div>
    )
  } else if (input.kind === 'changes') {
    editorContent = (
      <WorkspaceChangesDocument
        changes={changesQuery.data?.changes ?? []}
        generationKey={reviewGenerationKey}
        input={input}
      />
    )
  } else {
    editorContent = (
      <div className="flex h-full min-h-0 flex-col">
        {buffer?.error || buffer?.diskChanged ? (
          <div className="flex min-h-8 shrink-0 items-center gap-2 border-b border-border bg-muted/35 px-2 text-[11px]">
            <span className="min-w-0 flex-1 truncate text-amber-500">
              {buffer.error?.message ?? 'This file changed on disk.'}
            </span>
            {buffer.conflictSnapshot ? (
              <>
                <button
                  className="rounded-sm px-1.5 py-0.5 text-foreground hover:bg-muted"
                  onClick={() => setShowConflictDiff((current) => !current)}
                  type="button"
                >
                  Compare
                </button>
                <button
                  className="rounded-sm px-1.5 py-0.5 text-foreground hover:bg-muted"
                  onClick={() => void save(buffer.conflictSnapshot?.revision)}
                  type="button"
                >
                  Overwrite
                </button>
                <button
                  className="rounded-sm px-1.5 py-0.5 text-foreground hover:bg-muted"
                  onClick={() => setConfirmAction('revert')}
                  type="button"
                >
                  Revert
                </button>
              </>
            ) : null}
          </div>
        ) : null}
        {showConflictDiff && buffer?.conflictSnapshot ? (
          <div className="max-h-[45%] shrink-0 overflow-auto border-b border-border">
            <WorkspacePierreSingleDiff
              modified={buffer.conflictSnapshot.content}
              original={buffer.draft}
              path={input.path}
            />
          </div>
        ) : null}
        <div className="min-h-0 flex-1">
          <Editor
            key={input.id}
            keepCurrentModel
            language={monacoLanguageForPath(input.path)}
            onChange={(value) => {
              controller.edit(input.authorityKey, input.path, value ?? '')
              onDocumentChange?.()
            }}
            onMount={handleEditorMount}
            options={{
              ...editorOptions,
              ariaLabel: mutationAvailable
                ? `Edit ${input.path}`
                : `Read-only ${input.path}`,
              readOnly: !mutationAvailable,
            }}
            path={
              `pdo-workspace-file:///${encodeURIComponent(input.authorityKey)}`
              + `/${input.path.split('/').map(encodeURIComponent).join('/')}`
            }
            saveViewState
            theme={monacoTheme}
            value={buffer?.draft ?? filePayload?.content ?? ''}
          />
        </div>
      </div>
    )
  }

  return (
    <section
      aria-label={input.kind === 'changes' ? 'Changes' : input.path}
      className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden"
      data-testid="workspace-editor-content"
    >
      <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
        {editorContent}
      </div>
      <WorkspaceConfirmDialog
        confirmLabel={confirmAction === 'revert' ? 'Revert' : 'Discard'}
        description={
          confirmAction === 'revert'
            ? `Replace your unsaved draft of ${input.path} with the current disk version?`
            : `Discard your unsaved changes to ${input.path}?`
        }
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction === 'revert') {
            controller.revertToConflict(input.authorityKey, input.path)
            setShowConflictDiff(false)
          } else if (confirmAction === 'discard') {
            controller.discard(input.authorityKey, input.path)
          }
          setConfirmAction(null)
          onDocumentChange?.()
        }}
        open={confirmAction !== null}
        title={confirmAction === 'revert' ? 'Revert to disk version?' : 'Discard changes?'}
      />
    </section>
  )
}
