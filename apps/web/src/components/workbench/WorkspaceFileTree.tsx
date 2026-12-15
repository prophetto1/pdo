import {
  type ComponentType,
  type DragEvent as ReactDragEvent,
  type FormEvent as ReactFormEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { createPortal } from 'react-dom'
import type {
  ContextMenuItem,
  ContextMenuOpenContext,
  FileTree as PierreFileTreeModel,
  FileTreeRenameEvent,
  GitStatusEntry,
} from '@pierre/trees'
import { FileTree as PierreFileTree, useFileTree } from '@pierre/trees/react'
import { IconFolderCode } from '@tabler/icons-react'

import { FileTypeIcon } from '@/components/file-icons/FileTypeIcon'
import { type WorkspaceCreateKind } from '@/components/workbench/WorkspaceFileActions'
import { cn } from '@/lib/cn'
import { getTypographyRole, rowTypographyStyle, typographyStyle } from '@/lib/design-system'

export type WorkspaceTreeEntry = {
  path: string
  kind?: 'file' | 'directory'
  additions?: number
  deletions?: number
  status?: 'added' | 'modified' | 'deleted'
}

export type WorkspaceTreeCreateDraft = {
  kind: WorkspaceCreateKind
  name: string
  onCancel: () => void
  onNameChange: (name: string) => void
  onSubmit: (name?: string) => Promise<void>
  parent: string
  submitting: boolean
}

const fileListHeaderStyle = typographyStyle('workbench.fileListHeader')
const fileListMetaStyle = typographyStyle('workbench.fileRowMeta')
const fileListRowRole = getTypographyRole('workbench.fileRow')
const fileListRowStyle = rowTypographyStyle('workbench.fileRow')
const fileTreeStatStyle = typographyStyle('workbench.fileTreeStat')

const PIERRE_DRAFT_BASENAME = '__pdo-create-draft__'

function normalizeWorkspacePath(path: string) {
  return path.split('/').filter(Boolean).join('/')
}

function fromPierreTreePath(path: string) {
  return normalizeWorkspacePath(path)
}

function toPierreDirectoryPath(path: string) {
  const normalized = normalizeWorkspacePath(path)
  return normalized ? `${normalized}/` : ''
}

function toPierreTreePath(entry: WorkspaceTreeEntry) {
  const normalized = normalizeWorkspacePath(entry.path)
  return entry.kind === 'directory' ? `${normalized}/` : normalized
}

function useStablePierrePaths(entries: WorkspaceTreeEntry[]) {
  const nextPaths = entries.map(toPierreTreePath).filter(Boolean)
  const stablePathsRef = useRef(nextPaths)
  const previousPaths = stablePathsRef.current
  if (
    previousPaths.length !== nextPaths.length
    || previousPaths.some((path, index) => path !== nextPaths[index])
  ) stablePathsRef.current = nextPaths
  return stablePathsRef.current
}

function workspaceParentPath(path: string) {
  return normalizeWorkspacePath(path).split('/').slice(0, -1).join('/')
}

function expandPierreAncestors(model: PierreFileTreeModel, path: string) {
  const parts = normalizeWorkspacePath(path).split('/').filter(Boolean)
  for (let index = 1; index < parts.length; index += 1) {
    const ancestor = model.getItem(`${parts.slice(0, index).join('/')}/`)
    if (ancestor && 'expand' in ancestor) ancestor.expand()
  }
}

function selectOnlyPierrePath(model: PierreFileTreeModel, path: string) {
  for (const selectedPath of model.getSelectedPaths()) {
    if (selectedPath !== path) model.getItem(selectedPath)?.deselect()
  }
  const item = model.getItem(path)
  if (item && !item.isSelected()) item.select()
}

function createPierreDraftPath(
  createDraft: WorkspaceTreeCreateDraft,
  occupiedPaths: ReadonlySet<string>,
) {
  const parent = normalizeWorkspacePath(createDraft.parent)
  let suffix = 0
  while (true) {
    const basename = suffix === 0 ? PIERRE_DRAFT_BASENAME : `${PIERRE_DRAFT_BASENAME}-${suffix}`
    const workspacePath = parent ? `${parent}/${basename}` : basename
    const candidate = createDraft.kind === 'directory' ? `${workspacePath}/` : workspacePath
    if (!occupiedPaths.has(candidate)) return candidate
    suffix += 1
  }
}

function RowStats({
  additions,
  deletions,
  status,
}: {
  additions: number
  deletions: number
  status?: WorkspaceTreeEntry['status']
}) {
  if (additions <= 0 && deletions <= 0 && !status) {
    return null
  }

  return (
    <span
      className="working-set-line-counts ml-auto flex shrink-0 items-center gap-1 tabular-nums"
      style={fileTreeStatStyle}
    >
      <span className="text-emerald-500">+{additions}</span>
      <span className="text-rose-500">-{deletions}</span>
      {status ? (
        <span
          className={cn(
            'changes-decoration-badge min-w-3 text-center uppercase',
            status === 'added' && 'text-emerald-500',
            status === 'deleted' && 'text-rose-500',
            status === 'modified' && 'text-amber-400',
          )}
        >
          {status[0]}
        </span>
      ) : null}
    </span>
  )
}

function fileNameFromPath(path: string) {
  return path.split('/').filter(Boolean).at(-1) ?? path
}

function directoryFromPath(path: string) {
  const parts = path.split('/').filter(Boolean)
  return parts.length > 1 ? parts.slice(0, -1).join('/') : ''
}

function entryTotals(entries: WorkspaceTreeEntry[]) {
  return entries.reduce(
    (totals, entry) => ({
      additions: totals.additions + (entry.additions ?? 0),
      deletions: totals.deletions + (entry.deletions ?? 0),
    }),
    { additions: 0, deletions: 0 },
  )
}

export function WorkspaceFileList({
  className,
  emptyText = 'No files.',
  entries,
  headerIcon: HeaderIcon = IconFolderCode,
  headerLabel,
  onSelect,
  selectedPath,
  showStats = false,
  summaryPlacement = 'header',
}: {
  className?: string
  emptyText?: string
  entries: WorkspaceTreeEntry[]
  headerIcon?: ComponentType<{ className?: string }> | null
  headerLabel: string
  onSelect: (path: string) => void
  selectedPath: string
  showStats?: boolean
  summaryPlacement?: 'header' | 'footer'
}) {
  const sortedEntries = useMemo(
    () => [...entries].sort((a, b) => a.path.localeCompare(b.path)),
    [entries],
  )
  const totals = useMemo(() => entryTotals(entries), [entries])
  const summary = (
    <div
      className={
        summaryPlacement === 'footer'
          ? 'flex h-8 shrink-0 items-center gap-1.5 border-t border-border/25 px-2'
          : 'changes-files-header session-files-widget-header shrink-0'
      }
      data-testid="workspace-file-list-summary"
      style={fileListHeaderStyle}
    >
      <div
        className={
          summaryPlacement === 'footer'
            ? 'flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden'
            : 'session-files-widget-title'
        }
      >
        {HeaderIcon ? (
          <HeaderIcon className="size-3.5 shrink-0 text-[var(--vscode-descriptionForeground)]" />
        ) : null}
        <span
          className={
            summaryPlacement === 'footer'
              ? 'min-w-0 truncate font-medium text-foreground'
              : 'session-files-widget-title-label'
          }
        >
          {headerLabel}
        </span>
      </div>
      {showStats && (totals.additions > 0 || totals.deletions > 0) ? (
        <span
          className="ml-auto flex shrink-0 items-center gap-1 tabular-nums font-semibold"
          style={fileTreeStatStyle}
        >
          <span className="text-emerald-500">+{totals.additions}</span>
          <span className="text-rose-500">-{totals.deletions}</span>
        </span>
      ) : null}
    </div>
  )

  return (
    <div
      className={cn(
        'changes-file-list session-files-widget flex h-full w-full max-w-full min-h-0 min-w-0 flex-col overflow-hidden bg-transparent',
        className,
      )}
      data-testid="workspace-file-list"
    >
      {summaryPlacement === 'header' ? summary : null}
      {/* Only file rows scroll; either summary placement remains outside the listbox. */}
      <div
        aria-label={headerLabel}
        className="pdo-subtle-scrollbar session-files-widget-list min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto py-0.5"
        role="listbox"
      >
        {sortedEntries.length === 0 ? (
          <p
            className="px-2 py-6 text-center text-muted-foreground"
            style={typographyStyle('workbench.fileRow')}
          >
            {emptyText}
          </p>
        ) : (
          sortedEntries.map((entry) => {
            const isSelected = entry.path === selectedPath
            const directory = directoryFromPath(entry.path)

            return (
              <button
                aria-selected={isSelected}
                className={cn(
                  'session-files-widget-file flex h-[20px] w-full max-w-full cursor-pointer items-center gap-[6px] overflow-hidden rounded-sm px-1.5 text-left text-[var(--vscode-descriptionForeground)] hover:bg-[var(--vscode-list-hoverBackground)] hover:text-[var(--vscode-foreground)]',
                  isSelected &&
                    'selected bg-[var(--vscode-list-inactiveSelectionBackground)] text-[var(--vscode-foreground)]',
                )}
                key={entry.path}
                onClick={() => onSelect(entry.path)}
                role="option"
                style={{
                  ...fileListRowStyle,
                  fontWeight: isSelected
                    ? fileListRowRole.selectedFontWeight
                    : fileListRowRole.fontWeight,
                }}
                type="button"
              >
                <FileTypeIcon path={entry.path} size={14} />
                <span className="monaco-icon-label min-w-0 flex flex-1 basis-0 overflow-hidden">
                  <span className="monaco-icon-name-container min-w-0 flex-1 truncate">
                    <span
                      className={cn(
                        'label-name',
                        entry.status === 'deleted' &&
                          'text-muted-foreground line-through decoration-rose-400/80',
                      )}
                    >
                      {fileNameFromPath(entry.path)}
                    </span>
                    {directory ? (
                      <span className="ml-1.5 text-muted-foreground/70" style={fileListMetaStyle}>
                        {directory}
                      </span>
                    ) : null}
                  </span>
                  {showStats ? (
                    <RowStats
                      additions={entry.additions ?? 0}
                      deletions={entry.deletions ?? 0}
                      status={entry.status}
                    />
                  ) : null}
                </span>
              </button>
            )
          })
        )}
      </div>
      {summaryPlacement === 'footer' ? summary : null}
    </div>
  )
}

export function WorkspaceFileTree({
  className,
  createDraft,
  emptyText = 'No files.',
  entries,
  onDeleteEntry,
  onExternalDrop,
  onRenameEntry,
  onSelect,
  onSelectDirectory,
  rootName,
  selectedDirectory = '',
  selectedPath,
}: {
  className?: string
  createDraft?: WorkspaceTreeCreateDraft | null
  emptyText?: string
  entries: WorkspaceTreeEntry[]
  onDeleteEntry?: (path: string, kind: 'file' | 'directory') => void
  onExternalDrop?: (transfer: DataTransfer, targetPath: string) => void
  onRenameEntry?: (path: string, newName: string) => Promise<void> | void
  onSelect: (path: string) => void
  onSelectDirectory?: (path: string) => void
  rootName: string
  selectedPath: string
  selectedDirectory?: string
}) {
  const basePaths = useStablePierrePaths(entries)
  const basePathsRef = useRef(basePaths)
  basePathsRef.current = basePaths
  const occupiedPaths = useMemo(() => new Set(basePaths), [basePaths])
  const draftPath = useMemo(
    () => createDraft ? createPierreDraftPath(createDraft, occupiedPaths) : null,
    [createDraft?.kind, createDraft?.parent, occupiedPaths],
  )
  const paths = useMemo(
    () => draftPath ? [...basePaths, draftPath] : basePaths,
    [basePaths, draftPath],
  )
  const directoryPaths = useMemo(
    () => new Set(basePaths
      .filter((path) => path.endsWith('/'))
      .map(fromPierreTreePath)),
    [basePaths],
  )
  const gitStatusKey = entries
    .filter((entry) => entry.status)
    .map((entry) => `${toPierreTreePath(entry)}\u0000${entry.status}`)
    .join('\u0001')
  const gitStatus = useMemo<GitStatusEntry[]>(() => entries.flatMap((entry) => (
    entry.status ? [{ path: toPierreTreePath(entry), status: entry.status }] : []
  )), [gitStatusKey])

  const createDraftRef = useRef(createDraft)
  const directoryPathsRef = useRef(directoryPaths)
  const draftPathRef = useRef(draftPath)
  const modelRef = useRef<PierreFileTreeModel | null>(null)
  const pendingDraftDestinationRef = useRef<string | null>(null)
  const onSelectRef = useRef(onSelect)
  const onSelectDirectoryRef = useRef(onSelectDirectory)
  const onRenameEntryRef = useRef(onRenameEntry)
  const onDeleteEntryRef = useRef(onDeleteEntry)
  const renameTargetRef = useRef<string | null>(null)
  const [contextMenu, setContextMenu] = useState<{
    item: ContextMenuItem
    left: number
    top: number
  } | null>(null)
  createDraftRef.current = createDraft
  directoryPathsRef.current = directoryPaths
  draftPathRef.current = draftPath
  if (!createDraft) pendingDraftDestinationRef.current = null
  onSelectRef.current = onSelect
  onSelectDirectoryRef.current = onSelectDirectory
  onRenameEntryRef.current = onRenameEntry
  onDeleteEntryRef.current = onDeleteEntry

  const handleSelectionChange = useCallback((selectedPaths: readonly string[]) => {
    const pierrePath = selectedPaths.at(-1)
    if (
      !pierrePath
      || fromPierreTreePath(pierrePath) === fromPierreTreePath(draftPathRef.current ?? '')
      || fromPierreTreePath(pierrePath)
        === fromPierreTreePath(pendingDraftDestinationRef.current ?? '')
    ) {
      return
    }
    if (selectedPaths.length > 1 && modelRef.current) {
      selectOnlyPierrePath(modelRef.current, pierrePath)
      return
    }
    const workspacePath = fromPierreTreePath(pierrePath)
    if (pierrePath.endsWith('/') || directoryPathsRef.current.has(workspacePath)) {
      onSelectDirectoryRef.current?.(workspacePath)
    } else {
      onSelectRef.current(workspacePath)
    }
  }, [])

  const handleRename = useCallback((event: FileTreeRenameEvent) => {
    const draft = createDraftRef.current
    const currentDraftPath = draftPathRef.current
    if (
      draft
      && currentDraftPath
      && fromPierreTreePath(event.sourcePath) === fromPierreTreePath(currentDraftPath)
    ) {
      const name = fileNameFromPath(event.destinationPath)
      pendingDraftDestinationRef.current = event.destinationPath
      draft.onNameChange(name)
      void draft.onSubmit(name)
      queueMicrotask(() => modelRef.current?.resetPaths(basePathsRef.current))
      return
    }

    const currentRenameTarget = renameTargetRef.current
    if (
      !currentRenameTarget
      || fromPierreTreePath(event.sourcePath) !== fromPierreTreePath(currentRenameTarget)
    ) return
    const name = fileNameFromPath(event.destinationPath)
    const workspacePath = fromPierreTreePath(currentRenameTarget)
    renameTargetRef.current = null
    setContextMenu(null)
    const rename = onRenameEntryRef.current
    if (!rename) {
      queueMicrotask(() => modelRef.current?.resetPaths(basePathsRef.current))
      return
    }
    void Promise.resolve(rename(workspacePath, name))
      .finally(() => modelRef.current?.resetPaths(basePathsRef.current))
  }, [])

  const openContextMenu = useCallback((
    item: ContextMenuItem,
    context: ContextMenuOpenContext,
  ) => {
    context.close({ restoreFocus: false })
    if (!onRenameEntryRef.current && !onDeleteEntryRef.current) return
    setContextMenu({
      item,
      left: context.anchorRect.left,
      top: context.anchorRect.bottom + 4,
    })
  }, [])

  const beginRename = useCallback((item: ContextMenuItem) => {
    setContextMenu(null)
    renameTargetRef.current = item.path
    modelRef.current?.startRenaming(item.path)
  }, [])

  const deleteEntry = useCallback((item: ContextMenuItem) => {
    setContextMenu(null)
    onDeleteEntryRef.current?.(fromPierreTreePath(item.path), item.kind)
  }, [])

  useEffect(() => {
    if (!contextMenu) return
    const close = () => setContextMenu(null)
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close()
    }
    window.addEventListener('pointerdown', close)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('pointerdown', close)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [contextMenu])

  const initialPathsRef = useRef(paths)
  const initialGitStatusRef = useRef(gitStatus)
  const { model } = useFileTree({
    composition: {
      contextMenu: {
        enabled: true,
        onOpen: openContextMenu,
        triggerMode: 'right-click',
      },
    },
    gitStatus: initialGitStatusRef.current,
    onSelectionChange: handleSelectionChange,
    paths: initialPathsRef.current,
    search: true,
    renaming: {
      canRename: ({ path }) => (
        fromPierreTreePath(path) === fromPierreTreePath(draftPathRef.current ?? '')
        || fromPierreTreePath(path) === fromPierreTreePath(renameTargetRef.current ?? '')
      ),
      onRename: handleRename,
    },
  })
  modelRef.current = model

  useEffect(() => {
    model.resetPaths(paths)
  }, [model, paths])

  useEffect(() => {
    model.setGitStatus(gitStatus)
  }, [gitStatus, model])


  const selectedModelPath = selectedPath
    ? normalizeWorkspacePath(selectedPath)
    : selectedDirectory
      ? toPierreDirectoryPath(selectedDirectory)
      : null
  useEffect(() => {
    if (!selectedModelPath) return
    expandPierreAncestors(model, selectedModelPath)
    selectOnlyPierrePath(model, selectedModelPath)
    const item = model.getItem(selectedModelPath)
    if (!item) return
    model.scrollToPath(selectedModelPath, { focus: false })
  }, [basePaths, model, selectedModelPath])

  // Clear stale tree selection when no row is selected, so re-clicking the
  // last row still emits a selection change (Pierre skips no-op selections).
  useEffect(() => {
    if (selectedModelPath) return
    for (const selected of model.getSelectedPaths()) {
      model.getItem(selected)?.deselect()
    }
  }, [model, selectedModelPath])

  useEffect(() => model.onMutation('remove', (event) => {
    const currentDraftPath = draftPathRef.current
    if (
      currentDraftPath
      && fromPierreTreePath(event.path) === fromPierreTreePath(currentDraftPath)
    ) createDraftRef.current?.onCancel()
  }), [model])

  useEffect(() => {
    if (!createDraft || !draftPath || createDraft.submitting) return
    pendingDraftDestinationRef.current = null
    const parentPath = toPierreDirectoryPath(createDraft.parent)
    if (parentPath) {
      const parent = model.getItem(parentPath)
      if (parent && 'expand' in parent) parent.expand()
    }
    if (!model.getItem(draftPath)) model.resetPaths(paths)
    model.startRenaming(draftPath, { removeIfCanceled: true })
  }, [createDraft?.kind, createDraft?.parent, createDraft?.submitting, draftPath, model, paths])

  const resolveExternalDropTarget = useCallback((event: ReactDragEvent<HTMLElement>) => {
    const row = event.nativeEvent.composedPath().find((target) => (
      target instanceof HTMLElement && Boolean(target.dataset.itemPath)
    ))
    if (!(row instanceof HTMLElement)) return ''
    const path = fromPierreTreePath(row.dataset.itemPath ?? '')
    return row.dataset.itemType === 'folder' ? path : workspaceParentPath(path)
  }, [])

  const handleExternalDragOver = useCallback((event: ReactDragEvent<HTMLElement>) => {
    if (!onExternalDrop || !event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    const targetPath = resolveExternalDropTarget(event)
    if (targetPath) onSelectDirectory?.(targetPath)
  }, [onExternalDrop, onSelectDirectory, resolveExternalDropTarget])

  const handleExternalDrop = useCallback((event: ReactDragEvent<HTMLElement>) => {
    if (!onExternalDrop || !event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    onExternalDrop(event.dataTransfer, resolveExternalDropTarget(event))
  }, [onExternalDrop, resolveExternalDropTarget])

  const handleNativeRenameInput = useCallback((event: ReactFormEvent<HTMLElement>) => {
    const input = event.nativeEvent.composedPath().find((target) => (
      target instanceof HTMLInputElement && target.hasAttribute('data-item-rename-input')
    ))
    if (input instanceof HTMLInputElement) createDraftRef.current?.onNameChange(input.value)
  }, [])

  return (
    <div
      className={cn(
        'flex h-full w-full max-w-full min-h-0 min-w-0 flex-col overflow-hidden bg-transparent',
        className,
      )}
      data-testid="workspace-tree"
      onDragOver={handleExternalDragOver}
      onDrop={handleExternalDrop}
    >
      {entries.length === 0 && !createDraft ? (
        <p className="px-3 py-4 text-muted-foreground">{emptyText}</p>
      ) : (
        <PierreFileTree
          aria-label={`${rootName} files`}
          className="block h-full min-h-0 w-full min-w-0"
          model={model}
          onInputCapture={handleNativeRenameInput}
        />
      )}
      {contextMenu && typeof document !== 'undefined'
        ? createPortal(
            <div
              className="fixed z-50 min-w-36 rounded-sm border border-border bg-popover p-1 text-popover-foreground shadow-md"
              onContextMenu={(event) => event.preventDefault()}
              onPointerDown={(event) => event.stopPropagation()}
              role="menu"
              style={{ left: contextMenu.left, top: contextMenu.top }}
            >
              {onRenameEntry ? (
                <button
                  className="flex w-full items-center rounded-sm px-2 py-1.5 text-left text-xs outline-none hover:bg-accent hover:text-accent-foreground"
                  onClick={() => beginRename(contextMenu.item)}
                  role="menuitem"
                  type="button"
                >
                  Rename
                </button>
              ) : null}
              {onDeleteEntry ? (
                <button
                  className="flex w-full items-center rounded-sm px-2 py-1.5 text-left text-xs text-destructive outline-none hover:bg-accent"
                  onClick={() => deleteEntry(contextMenu.item)}
                  role="menuitem"
                  type="button"
                >
                  Delete
                </button>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </div>
  )
}
