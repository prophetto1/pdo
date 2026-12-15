import {
  DEFAULT_THEMES,
  parseDiffFromFile,
  type CodeViewItem,
  type CodeViewLineSelection,
} from '@pierre/diffs'
import {
  CodeView,
  type CodeViewHandle,
  MultiFileDiff,
  type WorkerInitializationRenderOptions,
  WorkerPoolContextProvider,
  type WorkerPoolOptions,
} from '@pierre/diffs/react'
import { useQueries, type QueryFunctionContext } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { getProjectWorkspaceDiff, type WorkspaceChange, type WorkspaceDiff } from '@/lib/workspace-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import type { ClientSessionScope } from '@/lib/session-scope'

function isMobileBrowser() {
  return globalThis.navigator != null
    && globalThis.navigator.maxTouchPoints > 0
    && globalThis.matchMedia?.('(max-width: 767px), (pointer: coarse)').matches === true
}

function getWorkerResourceLimits() {
  return isMobileBrowser()
    ? { poolSize: 1, totalASTLRUCacheSize: 10 }
    : { poolSize: 3, totalASTLRUCacheSize: 100 }
}

const workerResourceLimits = getWorkerResourceLimits()
const workerPoolOptions: WorkerPoolOptions = {
  poolSize: Math.min(
    Math.max(1, (globalThis.navigator?.hardwareConcurrency ?? 1) - 1),
    workerResourceLimits.poolSize,
  ),
  totalASTLRUCacheSize: workerResourceLimits.totalASTLRUCacheSize,
  workerFactory: () => new Worker(
    new URL('@pierre/diffs/worker/worker.js', import.meta.url),
    { type: 'module' },
  ),
}

const highlighterOptions: WorkerInitializationRenderOptions = {
  langs: ['cpp', 'css', 'go', 'python', 'rust', 'sh', 'swift', 'tsx', 'typescript', 'zig'],
  theme: DEFAULT_THEMES,
}
const REVIEW_DIFF_BATCH_SIZE = 4

type ReviewPayloadCache = {
  authorityKey: string
  collapsed: boolean
  changes: Array<Pick<WorkspaceChange, 'path' | 'status'>>
  generationKey: string
  items: CodeViewItem[]
  payloads: Array<WorkspaceDiff | undefined>
  revision: number
}

function containsBinaryContent(value: string | undefined) {
  return value?.includes('\u0000') ?? false
}

function reviewItemId(authorityKey: string, path: string) {
  return `${authorityKey}:diff:${path}`
}

function reviewInputsMatch(
  cache: ReviewPayloadCache,
  authorityKey: string,
  changes: WorkspaceChange[],
  payloads: Array<WorkspaceDiff | undefined>,
  collapsed: boolean,
  generationKey: string,
) {
  return cache.authorityKey === authorityKey
    && cache.collapsed === collapsed
    && cache.generationKey === generationKey
    && cache.changes.length === changes.length
    && cache.changes.every((change, index) => (
      change.path === changes[index]?.path && change.status === changes[index]?.status
    ))
    && cache.payloads.length === payloads.length
    && cache.payloads.every((payload, index) => payload === payloads[index])
}

function createReviewItems(
  authorityKey: string,
  changes: WorkspaceChange[],
  payloads: Array<WorkspaceDiff | undefined>,
  collapsed: boolean,
  generationKey: string,
  revision: number,
) {
  const items: CodeViewItem[] = []
  changes.forEach((change, index) => {
    const payload = payloads[index]
    if (
      !payload
      || containsBinaryContent(payload.original)
      || containsBinaryContent(payload.modified)
    ) return
    const cacheKey = `${authorityKey}:${generationKey}:${change.path}:${revision}`
    items.push({
      collapsed,
      fileDiff: parseDiffFromFile(
        change.status === 'added'
          ? null
          : { cacheKey: `${cacheKey}:old`, contents: payload.original, name: change.path },
        change.status === 'deleted'
          ? null
          : { cacheKey: `${cacheKey}:new`, contents: payload.modified, name: change.path },
      ),
      id: reviewItemId(authorityKey, change.path),
      type: 'diff',
      version: revision,
    })
  })
  return items
}

function useStableReviewItems(
  authorityKey: string,
  changes: WorkspaceChange[],
  payloads: Array<WorkspaceDiff | undefined>,
  collapsed: boolean,
  generationKey: string,
) {
  const cacheRef = useRef<ReviewPayloadCache>({
    authorityKey,
    collapsed,
    changes: [],
    generationKey,
    items: [],
    payloads: [],
    revision: 0,
  })
  if (!reviewInputsMatch(
    cacheRef.current,
    authorityKey,
    changes,
    payloads,
    collapsed,
    generationKey,
  )) {
    const revision = cacheRef.current.revision + 1
    cacheRef.current = {
      authorityKey,
      collapsed,
      changes: changes.map(({ path, status }) => ({ path, status })),
      generationKey,
      items: createReviewItems(
        authorityKey,
        changes,
        payloads,
        collapsed,
        generationKey,
        revision,
      ),
      payloads: [...payloads],
      revision,
    }
  }
  return cacheRef.current.items
}

function PierreDiffProvider({ children }: { children: React.ReactNode }) {
  return (
    <WorkerPoolContextProvider
      highlighterOptions={highlighterOptions}
      poolOptions={workerPoolOptions}
    >
      {children}
    </WorkerPoolContextProvider>
  )
}

export function WorkspacePierreSingleDiff({
  modified,
  original,
  path,
}: {
  modified: string
  original: string
  path: string
}) {
  return (
    <PierreDiffProvider>
      <MultiFileDiff
        newFile={{ contents: modified, name: path }}
        oldFile={{ contents: original, name: path }}
      />
    </PierreDiffProvider>
  )
}

export function WorkspacePierreReview({
  authorityKey,
  changes,
  generationKey,
  repositoryAttachmentPublicId,
  repositoryPublicId,
  scope,
  selectedPath,
}: {
  authorityKey: string
  changes: WorkspaceChange[]
  generationKey: string | null
  repositoryAttachmentPublicId: string
  repositoryPublicId: string
  scope: ClientSessionScope
  selectedPath: string
}) {
  const viewerRef = useRef<CodeViewHandle<undefined> | null>(null)
  const [collapseMode, setCollapseMode] = useState<'expanded' | 'collapsed'>('expanded')
  const [diffStyle, setDiffStyle] = useState<'split' | 'unified'>(() => (
    typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
      ? 'unified'
      : 'split'
  ))
  const [lineNumbers, setLineNumbers] = useState(true)
  const [loadLimit, setLoadLimit] = useState(REVIEW_DIFF_BATCH_SIZE)
  const [overflow, setOverflow] = useState<'wrap' | 'scroll'>('scroll')
  const [selectedLines, setSelectedLines] = useState<CodeViewLineSelection | null>(null)

  useEffect(() => {
    const mediaQuery = window.matchMedia('(max-width: 767px)')
    const updateDiffStyle = (matches: boolean) => setDiffStyle(matches ? 'unified' : 'split')
    const handleChange = (event: MediaQueryListEvent) => updateDiffStyle(event.matches)
    updateDiffStyle(mediaQuery.matches)
    mediaQuery.addEventListener('change', handleChange)
    return () => mediaQuery.removeEventListener('change', handleChange)
  }, [])

  const resolvedGenerationKey = generationKey ?? 'reconciling'
  const scopeKey = `${authorityKey}\u0000${resolvedGenerationKey}`
  const changesKey = changes.map((change) => change.path).join('\u0000')
  useEffect(() => {
    setLoadLimit(REVIEW_DIFF_BATCH_SIZE)
    setSelectedLines(null)
  }, [changesKey, scopeKey])

  const diffQueries = useQueries({
    queries: changes.map((change, index) => ({
      enabled: generationKey !== null && (index < loadLimit || change.path === selectedPath),
      queryFn: async ({ signal }: QueryFunctionContext) => {
        const payload = await getProjectWorkspaceDiff(scope, change.path, signal)
        if (
          payload.repository_public_id !== repositoryPublicId
          || payload.repository_attachment_public_id !== repositoryAttachmentPublicId
          || payload.path !== change.path
        ) throw new Error(`Workspace diff authority mismatch for ${change.path}.`)
        return payload
      },
      queryKey: QUERY_KEYS.projectWorkspace.diff(
        scope,
        authorityKey,
        resolvedGenerationKey,
        change.path,
      ),
      refetchOnWindowFocus: false,
      retry: 1,
    })),
  })
  const payloads = diffQueries.map((query) => query.data)
  const batchEnd = Math.min(loadLimit, changes.length)
  const currentBatchSettled = diffQueries
    .slice(0, batchEnd)
    .every((query) => query.data !== undefined || query.isError)
  useEffect(() => {
    if (!currentBatchSettled || loadLimit >= changes.length) return
    setLoadLimit((current) => Math.min(changes.length, current + REVIEW_DIFF_BATCH_SIZE))
  }, [changes.length, currentBatchSettled, loadLimit])
  const collapsed = collapseMode === 'collapsed'
  const items = useStableReviewItems(
    authorityKey,
    changes,
    payloads,
    collapsed,
    resolvedGenerationKey,
  )
  const loadingCount = changes.length - diffQueries.filter((query) => (
    query.data !== undefined || query.isError
  )).length
  const errorCount = diffQueries.filter((query) => query.isError).length
  const failedDiffs = diffQueries.flatMap((query, index) => (
    query.isError
      ? [{ error: query.error, path: changes[index]?.path ?? 'unknown' }]
      : []
  ))
  const binaryCount = payloads.filter((payload) => (
    containsBinaryContent(payload?.original) || containsBinaryContent(payload?.modified)
  )).length
  const additions = changes.reduce((total, change) => total + change.additions, 0)
  const deletions = changes.reduce((total, change) => total + change.deletions, 0)

  const options = useMemo(() => ({
    diffStyle,
    disableLineNumbers: !lineNumbers,
    enableLineSelection: true,
    overflow,
    stickyHeaders: true,
  }) as const, [diffStyle, lineNumbers, overflow])

  useEffect(() => {
    const selectedItemId = reviewItemId(authorityKey, selectedPath)
    if (!selectedPath || !items.some((item) => item.id === selectedItemId)) return
    viewerRef.current?.scrollTo({
      align: 'start',
      behavior: 'smooth-auto',
      id: selectedItemId,
      type: 'item',
    })
  }, [authorityKey, items, selectedPath])

  const retryFailed = useCallback(() => {
    void Promise.all(diffQueries.filter((query) => query.isError).map((query) => query.refetch()))
  }, [diffQueries])

  return (
    <PierreDiffProvider>
      <section
        className="flex h-full min-h-0 min-w-0 flex-col bg-background"
        data-review-source="local-project"
        data-testid="workspace-diffshub-review"
      >
        <div
          aria-label="Repository review controls"
          className="flex min-h-9 shrink-0 flex-wrap items-center gap-1 border-b border-border px-2 py-1"
          role="toolbar"
        >
          <Button
            aria-pressed={diffStyle === 'split'}
            onClick={() => setDiffStyle('split')}
            size="xs"
            type="button"
            variant={diffStyle === 'split' ? 'secondary' : 'ghost'}
          >
            Split
          </Button>
          <Button
            aria-pressed={diffStyle === 'unified'}
            onClick={() => setDiffStyle('unified')}
            size="xs"
            type="button"
            variant={diffStyle === 'unified' ? 'secondary' : 'ghost'}
          >
            Unified
          </Button>
          <Button
            aria-pressed={overflow === 'wrap'}
            onClick={() => setOverflow((current) => current === 'wrap' ? 'scroll' : 'wrap')}
            size="xs"
            type="button"
            variant={overflow === 'wrap' ? 'secondary' : 'ghost'}
          >
            {overflow === 'wrap' ? 'Scroll lines' : 'Wrap lines'}
          </Button>
          <Button
            aria-pressed={lineNumbers}
            onClick={() => setLineNumbers((current) => !current)}
            size="xs"
            type="button"
            variant={lineNumbers ? 'secondary' : 'ghost'}
          >
            Line numbers
          </Button>
          <Button
            aria-pressed={collapsed}
            onClick={() => setCollapseMode((current) => (
              current === 'expanded' ? 'collapsed' : 'expanded'
            ))}
            size="xs"
            type="button"
            variant="ghost"
          >
            {collapsed ? 'Expand all' : 'Collapse all'}
          </Button>
          <span className="ml-auto text-xs tabular-nums text-muted-foreground">
            {changes.length} files · +{additions} −{deletions}
            {loadingCount > 0 ? ` · loading ${loadingCount}` : ''}
            {binaryCount > 0 ? ` · ${binaryCount} binary` : ''}
          </span>
        </div>

        {errorCount > 0 ? (
          <div className="flex shrink-0 flex-col gap-1 border-b border-destructive/30 px-3 py-2 text-xs text-destructive">
            <div className="flex items-center gap-2">
              <span>{errorCount} diff{errorCount === 1 ? '' : 's'} could not be loaded.</span>
              <Button onClick={retryFailed} size="xs" type="button" variant="outline">
                Retry
              </Button>
            </div>
            <ul className="max-h-20 overflow-auto font-mono">
              {failedDiffs.map(({ error, path }) => (
                <li key={path}>
                  {path}: {error instanceof Error ? error.message : 'Preview unavailable.'}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        <div
          className="min-h-0 min-w-0 flex-1"
          data-testid="workspace-pierre-code-view"
        >
          {items.length === 0 && loadingCount > 0 ? (
            <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
              Loading repository changes…
            </div>
          ) : items.length === 0 ? (
            <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
              No text changes to review.
            </div>
          ) : (
            <CodeView
              ref={viewerRef}
              className="h-full min-h-0 overflow-y-auto overflow-x-clip"
              items={items}
              onSelectedLinesChange={setSelectedLines}
              options={options}
              selectedLines={selectedLines}
            />
          )}
        </div>
      </section>
    </PierreDiffProvider>
  )
}
