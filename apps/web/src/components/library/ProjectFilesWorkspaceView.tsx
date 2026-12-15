'use client'

import { type ReactNode, useCallback, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { type WorkspaceCreateKind, WorkspaceFileActions } from '@/components/workbench/WorkspaceFileActions'
import {
  type WorkspaceTreeCreateDraft,
  WorkspaceFileTree,
} from '@/components/workbench/WorkspaceFileTree'
import '@/components/workbench/project-threads.css'
import type { LibraryScope } from '@/lib/library-route-state'
import {
  createProjectDirectory,
  createProjectFile,
  deleteProjectEntry,
  getProjectFilesCapabilities,
  getProjectFilesChanges,
  getProjectFilesDiff,
  getProjectFilesFile,
  getProjectFilesTree,
  importProjectFile,
  renameProjectEntry,
  type ProjectWorkspaceMutationAuthority,
} from '@/lib/workspace-api'
import { isLocalPdoRuntime } from '@/lib/pdo-api'

type ExplorerSurface = 'explorer' | 'changes'

type DeleteTarget = {
  kind: 'file' | 'directory'
  path: string
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'The file operation failed.'
}

function parentPath(path: string): string {
  return path.split('/').filter(Boolean).slice(0, -1).join('/')
}

function WorkspaceUnavailable({ message }: { message: string }) {
  return (
    <Alert className="m-4 max-w-xl" variant="destructive">
      <AlertCircle aria-hidden="true" />
      <AlertTitle>Working folder unavailable</AlertTitle>
      <AlertDescription>{message}</AlertDescription>
    </Alert>
  )
}

function WorkspaceStatus({ children }: { children: string }) {
  return <p className="p-4 text-sm text-muted-foreground">{children}</p>
}

function FileViewTabs({ surface, onSurfaceChange }: {
  surface: ExplorerSurface
  onSurfaceChange?: (surface: ExplorerSurface) => void
}) {
  if (!onSurfaceChange) return <div className="h-9 shrink-0 border-b border-border" />
  return (
    <div
      className="flex h-9 shrink-0 items-stretch border-b border-border bg-[color-mix(in_oklab,var(--muted)_35%,transparent)] px-1 text-foreground"
      data-testid="project-files-tabs"
    >
      <Tabs
        className="!flex h-full min-w-0 flex-row items-stretch gap-0 overflow-hidden"
        onValueChange={(value) => onSurfaceChange(value as ExplorerSurface)}
        value={surface}
      >
        <TabsList
          aria-label="File views"
          className="!m-0 !h-full !w-auto !min-w-0 !max-w-none !rounded-none !bg-transparent !p-0 text-muted-foreground !shadow-none"
        >
          {([
            ['explorer', 'Explorer'],
            ['changes', 'Changes'],
          ] as const).map(([value, label]) => (
            <TabsTrigger
              className="!inline-flex h-full min-h-0 items-center justify-start gap-1 rounded-none border-0 bg-transparent px-2.5 py-0 text-left text-xs font-normal leading-none text-muted-foreground shadow-none after:!hidden hover:bg-muted hover:text-foreground focus-visible:z-10 focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring data-[state=active]:bg-background data-[state=active]:text-foreground data-[state=active]:shadow-[inset_0_1px_0_0_var(--border)] dark:data-active:bg-[var(--surface-content-page)]"
              key={value}
              style={{ flex: '0 0 auto' }}
              value={value}
            >
              <span className="whitespace-nowrap">{label}</span>
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
    </div>
  )
}

function ExplorerSurface({ scope, tabs }: { scope: LibraryScope; tabs: ReactNode }) {
  const queryClient = useQueryClient()
  const [selectedPath, setSelectedPath] = useState('')
  const [selectedDirectory, setSelectedDirectory] = useState('')
  const [createDraft, setCreateDraft] = useState<WorkspaceTreeCreateDraft | null>(null)
  const [mutationError, setMutationError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null)
  const [uploading, setUploading] = useState(false)

  const treeQuery = useQuery({
    queryKey: ['project-files-tree', scope.organizationPublicId, scope.projectPublicId],
    queryFn: ({ signal }) => getProjectFilesTree(scope, signal),
  })
  const tree = treeQuery.data
  const entries = useMemo(() => {
    if (!tree) return []
    return [
      ...tree.directories.map((path) => ({ kind: 'directory' as const, path })),
      ...tree.files.map((path) => ({ kind: 'file' as const, path })),
    ]
  }, [tree])

  const capabilitiesQuery = useQuery({
    queryKey: ['project-files-capabilities', scope.organizationPublicId, scope.projectPublicId],
    queryFn: ({ signal }) => getProjectFilesCapabilities(scope, signal),
  })
  const capabilities = capabilitiesQuery.data
  const authority: ProjectWorkspaceMutationAuthority | null = capabilities
    ? {
        project_repository_binding_id: capabilities.project_repository_binding_id,
        repository_public_id: capabilities.repository_public_id,
      }
    : null
  const writable = capabilities?.mutation.state === 'available'

  const targetDirectory = selectedDirectory || (selectedPath ? parentPath(selectedPath) : '')

  const refresh = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({
        queryKey: ['project-files-tree', scope.organizationPublicId, scope.projectPublicId],
      }),
      queryClient.invalidateQueries({ queryKey: ['project-files-file'] }),
      queryClient.invalidateQueries({ queryKey: ['project-files-changes'] }),
      queryClient.invalidateQueries({ queryKey: ['project-files-diff'] }),
    ])
  }, [queryClient, scope.organizationPublicId, scope.projectPublicId])

  const fileQuery = useQuery({
    enabled: Boolean(selectedPath && tree),
    queryKey: [
      'project-files-file',
      scope.organizationPublicId,
      scope.projectPublicId,
      selectedPath,
    ],
    queryFn: ({ signal }) => getProjectFilesFile(scope, selectedPath, signal),
  })

  const beginCreate = useCallback((kind: WorkspaceCreateKind) => {
    const parent = targetDirectory
    setMutationError(null)
    setCreateDraft({
      kind,
      name: '',
      onCancel: () => setCreateDraft(null),
      onNameChange: (name) => setCreateDraft((current) => (
        current ? { ...current, name } : current
      )),
      onSubmit: async (submittedName) => {
        const name = (submittedName ?? '').trim()
        if (!name) {
          setCreateDraft(null)
          return
        }
        if (!authority) {
          setCreateDraft(null)
          setMutationError('The working folder is not writable.')
          return
        }
        setCreateDraft((current) => (current ? { ...current, submitting: true } : current))
        try {
          const result = kind === 'file'
            ? await createProjectFile(scope, authority, { name, parent })
            : await createProjectDirectory(scope, authority, { name, parent })
          await refresh()
          const createdPath = result.path ?? (parent ? `${parent}/${name}` : name)
          if (kind === 'directory') {
            setSelectedDirectory(createdPath)
            setSelectedPath('')
          } else {
            setSelectedPath(createdPath)
            setSelectedDirectory('')
          }
          setCreateDraft(null)
        } catch (error) {
          setCreateDraft(null)
          setMutationError(errorMessage(error))
        }
      },
      parent,
      submitting: false,
    })
  }, [authority, refresh, scope, targetDirectory])

  const renameEntry = useCallback(async (path: string, newName: string) => {
    if (!authority) {
      setMutationError('The working folder is not writable.')
      return
    }
    setMutationError(null)
    try {
      const result = await renameProjectEntry(scope, authority, { new_name: newName, path })
      await refresh()
      const newPath = result.new_path ?? (path.includes('/')
        ? `${parentPath(path)}/${newName}`
        : newName)
      if (result.kind === 'directory') {
        setSelectedDirectory(newPath)
        setSelectedPath('')
      } else {
        setSelectedPath(newPath)
        setSelectedDirectory('')
      }
    } catch (error) {
      setMutationError(errorMessage(error))
    }
  }, [authority, refresh, scope])

  const confirmDelete = useCallback(async () => {
    const target = deleteTarget
    if (!target || !authority) return
    setMutationError(null)
    try {
      await deleteProjectEntry(scope, authority, { path: target.path })
      await refresh()
      if (
        selectedPath === target.path
        || selectedPath.startsWith(`${target.path}/`)
        || selectedDirectory === target.path
        || selectedDirectory.startsWith(`${target.path}/`)
      ) {
        setSelectedPath('')
        setSelectedDirectory('')
      }
      setDeleteTarget(null)
    } catch (error) {
      setMutationError(errorMessage(error))
    }
  }, [authority, deleteTarget, refresh, scope, selectedDirectory, selectedPath])

  const uploadFiles = useCallback(async (files: File[]) => {
    if (!authority || !files.length) return
    setMutationError(null)
    setUploading(true)
    try {
      for (const file of files) {
        const result = await importProjectFile(scope, authority, {
          file,
          name: file.name,
          parent: targetDirectory,
        })
        const importedPath = result.path
          ?? (targetDirectory ? `${targetDirectory}/${file.name}` : file.name)
        setSelectedPath(importedPath)
        setSelectedDirectory('')
        await refresh()
      }
    } catch (error) {
      setMutationError(errorMessage(error))
      await refresh()
    } finally {
      setUploading(false)
    }
  }, [authority, refresh, scope, targetDirectory])

  const treeErrorStatus = (treeQuery.error as { status?: number } | null)?.status
  const hosted = typeof window !== 'undefined' && !isLocalPdoRuntime(window.location.href)
  const treeErrorMessage = treeQuery.isError
    ? treeErrorStatus === 401 || treeErrorStatus === 403
      ? hosted
        ? 'This project’s working folder is on a local device. Open the local PDO app to use it.'
        : 'This project working folder is only available on the device where the folder is attached and the local runtime is connected.'
      : treeQuery.error instanceof Error
        ? treeQuery.error.message
        : 'The project working folder could not be loaded.'
    : null

  return (
    <>
      <div className="pdo-thread-workspace flex h-full min-h-0 w-full">
        <aside className="pdo-thread-list" data-testid="project-files-list">
          <header className="pdo-thread-list-header">
            <h2>Explorer</h2>
          </header>
          {!treeErrorMessage ? (
            <WorkspaceFileActions
              disabled={!writable || !authority || uploading}
              error={mutationError}
              onBeginCreate={beginCreate}
              onFiles={(files) => void uploadFiles(files)}
              rootName={tree?.root ?? 'workspace'}
              targetPath={targetDirectory}
            />
          ) : null}
          {treeErrorMessage ? (
            <WorkspaceUnavailable message={treeErrorMessage} />
          ) : (
            <WorkspaceFileTree
              className="box-border min-h-0 flex-1 px-2 py-1"
              createDraft={createDraft}
              emptyText={treeQuery.isLoading ? 'Loading files...' : tree?.truncated ? 'File tree is truncated.' : 'No files.'}
              entries={entries}
              onDeleteEntry={writable ? (path, kind) => setDeleteTarget({ kind, path }) : undefined}
              onExternalDrop={writable ? (transfer) => { void uploadFiles(Array.from(transfer.files)) } : undefined}
              onRenameEntry={writable ? renameEntry : undefined}
              onSelect={(path) => {
                setSelectedPath(path)
                setSelectedDirectory('')
              }}
              onSelectDirectory={(path) => {
                setSelectedDirectory(path)
                setSelectedPath('')
              }}
              rootName={tree?.root ?? 'workspace'}
              selectedDirectory={selectedDirectory}
              selectedPath={selectedPath}
            />
          )}
        </aside>
        <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background dark:bg-[var(--surface-content-page)]" data-testid="project-files-preview">
          {tabs}
          <div className="min-h-0 flex-1 overflow-hidden">
            {treeErrorMessage ? (
              <WorkspaceStatus>{treeErrorMessage}</WorkspaceStatus>
            ) : !selectedPath ? (
              <WorkspaceStatus>Select a file to inspect the working folder.</WorkspaceStatus>
            ) : fileQuery.isError ? (
              <WorkspaceStatus>{fileQuery.error instanceof Error ? fileQuery.error.message : 'The file could not be read.'}</WorkspaceStatus>
            ) : fileQuery.isLoading || !fileQuery.data ? (
              <WorkspaceStatus>Loading file...</WorkspaceStatus>
            ) : (
              <div className="flex h-full min-h-0 flex-col">
                <div className="flex h-9 shrink-0 items-center justify-between border-b border-border/40 px-3 text-xs">
                  <span className="truncate font-medium">{fileQuery.data.path}</span>
                  <span className="shrink-0 text-muted-foreground">{fileQuery.data.size} bytes</span>
                </div>
                <ScrollArea className="min-h-0 flex-1">
                  <pre className="whitespace-pre-wrap break-words p-4 text-xs leading-5">{fileQuery.data.content}</pre>
                </ScrollArea>
              </div>
            )}
          </div>
        </main>
      </div>
      <AlertDialog open={Boolean(deleteTarget)} onOpenChange={(open) => {
        if (!open) setDeleteTarget(null)
      }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete {deleteTarget?.path}?</AlertDialogTitle>
            <AlertDialogDescription>
              This removes the {deleteTarget?.kind === 'directory' ? 'empty folder' : 'file'} from the working tree.
              It cannot be undone from this surface yet.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => void confirmDelete()}>Delete</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
}

function ChangesSurface({ scope, tabs }: { scope: LibraryScope; tabs: ReactNode }) {
  const [selectedPath, setSelectedPath] = useState('')
  const changesQuery = useQuery({
    queryKey: ['project-files-changes', scope.organizationPublicId, scope.projectPublicId],
    queryFn: ({ signal }) => getProjectFilesChanges(scope, signal),
  })
  const diffQuery = useQuery({
    enabled: Boolean(selectedPath && changesQuery.data),
    queryKey: [
      'project-files-diff',
      scope.organizationPublicId,
      scope.projectPublicId,
      selectedPath,
    ],
    queryFn: ({ signal }) => getProjectFilesDiff(scope, selectedPath, signal),
  })
  const changesError = changesQuery.isError
    ? changesQuery.error instanceof Error
      ? changesQuery.error.message
      : 'Source control could not be loaded.'
    : null
  const changes = changesQuery.data?.changes ?? []
  return (
    <div className="pdo-thread-workspace flex h-full min-h-0 w-full">
      <aside className="pdo-thread-list" data-testid="project-files-list">
        <header className="pdo-thread-list-header">
          <h2>Changes</h2>
        </header>
        {changesError ? (
          <WorkspaceUnavailable message={changesError} />
        ) : (
          <WorkspaceFileTree
            className="box-border min-h-0 flex-1 px-2 py-1"
            emptyText={changesQuery.isLoading ? 'Loading changes...' : 'No working-tree changes.'}
            entries={changes.map((change) => ({ ...change, kind: 'file' as const }))}
            onSelect={setSelectedPath}
            rootName={changesQuery.data?.root ?? 'changes'}
            selectedPath={selectedPath}
          />
        )}
      </aside>
      <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background dark:bg-[var(--surface-content-page)]" data-testid="project-files-preview">
        {tabs}
        <div className="min-h-0 flex-1 overflow-hidden">
          {changesError ? (
            <WorkspaceStatus>{changesError}</WorkspaceStatus>
          ) : !selectedPath ? (
            <WorkspaceStatus>Select a change to inspect its diff.</WorkspaceStatus>
          ) : diffQuery.isError ? (
            <WorkspaceStatus>{diffQuery.error instanceof Error ? diffQuery.error.message : 'The diff could not be loaded.'}</WorkspaceStatus>
          ) : diffQuery.isLoading || !diffQuery.data ? (
            <WorkspaceStatus>Loading diff...</WorkspaceStatus>
          ) : (
            <ScrollArea className="h-full">
              <pre className="whitespace-pre-wrap break-words p-4 text-xs leading-5">{diffQuery.data.modified}</pre>
            </ScrollArea>
          )}
        </div>
      </main>
    </div>
  )
}

export function ProjectFilesWorkspaceView({ scope, surface, onSurfaceChange }: {
  scope: LibraryScope
  surface: ExplorerSurface
  onSurfaceChange?: (surface: ExplorerSurface) => void
}) {
  const tabs = <FileViewTabs onSurfaceChange={onSurfaceChange} surface={surface} />
  return surface === 'changes'
    ? <ChangesSurface scope={scope} tabs={tabs} />
    : <ExplorerSurface scope={scope} tabs={tabs} />
}
