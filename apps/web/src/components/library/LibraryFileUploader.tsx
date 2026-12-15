'use client'

import {
  IconAlertCircle,
  IconCheck,
  IconFile,
  IconRefresh,
  IconUpload,
  IconX,
} from '@tabler/icons-react'
import {
  type ChangeEvent,
  type DragEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import { cn } from '@/lib/cn'
import {
  LibraryUploadAbortError,
  uploadFileToLibraryWithProgress,
  type LibraryAsset,
  type LibraryUploadConfig,
} from '@/lib/library-api'

type UploadStatus =
  | 'queued'
  | 'reserving'
  | 'uploading'
  | 'completing'
  | 'uploaded'
  | 'failed'
  | 'cancelled'

type QueueItem = {
  id: string
  file: File
  status: UploadStatus
  progress: number
  loaded: number
  total: number
  error: string | null
  asset: LibraryAsset | null
}

export type LibraryFileUploaderProps = {
  config: LibraryUploadConfig | null
  configError?: unknown
  configLoading?: boolean
  onOpenChange?: (open: boolean) => void
  onQueueSettled?: () => void
  onUploadComplete: (asset: LibraryAsset) => void
  open?: boolean
  projectPublicId: string
  variant?: 'dialog' | 'inline'
  organizationPublicId: string
}

const TERMINAL_STATUSES = new Set<UploadStatus>(['uploaded', 'failed', 'cancelled'])

function makeQueueId() {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function formatBytes(value: number) {
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`
  return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function statusLabel(status: UploadStatus) {
  switch (status) {
    case 'queued':
      return 'Queued'
    case 'reserving':
      return 'Reserving'
    case 'uploading':
      return 'Uploading'
    case 'completing':
      return 'Completing'
    case 'uploaded':
      return 'Uploaded'
    case 'failed':
      return 'Failed'
    case 'cancelled':
      return 'Cancelled'
  }
}

function errorMessage(error: unknown) {
  if (error instanceof Error) return error.message
  return 'Upload failed.'
}

function configErrorMessage(error: unknown) {
  if (!error) return 'Upload configuration unavailable.'
  if (error instanceof Error) return error.message
  return 'Upload configuration unavailable.'
}

function isTerminal(status: UploadStatus) {
  return TERMINAL_STATUSES.has(status)
}

function acceptAttribute(config: LibraryUploadConfig | null) {
  if (!config) return undefined
  return [...config.accepted_mime_types, ...config.accepted_extensions].join(',') || undefined
}

export function LibraryFileUploader({
  config,
  configError,
  configLoading = false,
  onOpenChange,
  onQueueSettled,
  onUploadComplete,
  open,
  projectPublicId,
  variant = 'dialog',
  organizationPublicId,
}: LibraryFileUploaderProps) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const controllersRef = useRef<Map<string, AbortController>>(new Map())
  const startedRef = useRef<Set<string>>(new Set())
  const settledNotifiedRef = useRef(false)
  const lifetimeRef = useRef({ active: false, generation: 0 })
  useEffect(() => {
    const lifetime = lifetimeRef.current
    lifetime.active = true
    lifetime.generation += 1
    return () => {
      lifetime.active = false
      lifetime.generation += 1
      for (const controller of controllersRef.current.values()) controller.abort()
      controllersRef.current.clear()
      startedRef.current.clear()
    }
  }, [organizationPublicId, projectPublicId])
  const [isDragging, setIsDragging] = useState(false)
  const [queue, setQueue] = useState<QueueItem[]>([])

  const canSelectFiles = Boolean(config) && !configLoading && !configError
  const hasActiveUploads = queue.some((item) => !isTerminal(item.status))
  const maxFileLabel = config ? formatBytes(config.max_file_bytes) : 'Unavailable'
  const accept = useMemo(() => acceptAttribute(config), [config])

  const updateItem = useCallback((id: string, patch: Partial<QueueItem>) => {
    setQueue((current) =>
      current.map((item) => (item.id === id ? { ...item, ...patch } : item)),
    )
  }, [])

  const startUpload = useCallback(
    async (item: QueueItem) => {
      const controller = new AbortController()
      const generation = lifetimeRef.current.generation
      // The reservation stays bound to this invocation's scope. Disposal cancels
      // work and suppresses callbacks; it cannot undo a committed server upload.
      const isCurrent = () => lifetimeRef.current.active
        && lifetimeRef.current.generation === generation && !controller.signal.aborted
      controllersRef.current.set(item.id, controller)
      updateItem(item.id, {
        status: 'reserving',
        error: null,
        progress: 0,
        loaded: 0,
        total: item.file.size,
      })

      try {
        updateItem(item.id, { status: 'uploading' })
        const result = await uploadFileToLibraryWithProgress(
          organizationPublicId,
          projectPublicId,
          item.file,
          {
          signal: controller.signal,
          onProgress: (progress) => {
            if (!isCurrent()) return
            updateItem(item.id, {
              status: 'uploading',
              progress: progress.percent,
              loaded: progress.loaded,
              total: progress.total,
            })
          },
          },
        )
        if (!isCurrent()) return
        updateItem(item.id, {
          asset: result.asset,
          error: null,
          loaded: item.file.size,
          progress: 100,
          status: 'completing',
          total: item.file.size,
        })
        onUploadComplete(result.asset)
        updateItem(item.id, {
          asset: result.asset,
          status: 'uploaded',
        })
      } catch (error) {
        if (!isCurrent()) return
        updateItem(item.id, {
          error: error instanceof LibraryUploadAbortError ? null : errorMessage(error),
          status: error instanceof LibraryUploadAbortError ? 'cancelled' : 'failed',
        })
      } finally {
        if (controllersRef.current.get(item.id) === controller) controllersRef.current.delete(item.id)
      }
    },
    [onUploadComplete, projectPublicId, updateItem, organizationPublicId],
  )

  const enqueueFiles = useCallback(
    (fileList: FileList | File[]) => {
      if (!config) return
      const files = Array.from(fileList)
      if (files.length === 0) return

      const activeOrQueued = queue.filter((item) => !isTerminal(item.status)).length
      const availableSlots = Math.max(0, config.max_files_per_batch - activeOrQueued)
      const acceptedFiles = files.slice(0, availableSlots)
      const rejectedFiles = files.slice(availableSlots)

      const acceptedItems = acceptedFiles.map<QueueItem>((file) => {
        const tooLarge = file.size > config.max_file_bytes
        return {
          id: makeQueueId(),
          file,
          status: tooLarge ? 'failed' : 'queued',
          progress: 0,
          loaded: 0,
          total: file.size,
          error: tooLarge ? `File exceeds ${formatBytes(config.max_file_bytes)}.` : null,
          asset: null,
        }
      })
      const rejectedItems = rejectedFiles.map<QueueItem>((file) => ({
        id: makeQueueId(),
        file,
        status: 'failed',
        progress: 0,
        loaded: 0,
        total: file.size,
        error: `Batch limit is ${config.max_files_per_batch} files.`,
        asset: null,
      }))
      const nextItems = [...acceptedItems, ...rejectedItems]

      if (nextItems.length === 0) return
      settledNotifiedRef.current = false
      setQueue((current) => [...current, ...nextItems])
    },
    [config, queue],
  )

  useEffect(() => {
    queue
      .filter((item) => item.status === 'queued' && !startedRef.current.has(item.id))
      .forEach((item) => {
        startedRef.current.add(item.id)
        void startUpload(item)
      })
  }, [queue, startUpload])

  useEffect(() => {
    if (!lifetimeRef.current.active || queue.length === 0 || hasActiveUploads || settledNotifiedRef.current) return
    settledNotifiedRef.current = true
    onQueueSettled?.()
  }, [hasActiveUploads, onQueueSettled, queue.length])

  function openFilePicker() {
    inputRef.current?.click()
  }

  function onInputChange(event: ChangeEvent<HTMLInputElement>) {
    // FileList is live: resetting the input can empty it before enqueueFiles.
    const files = Array.from(event.currentTarget.files ?? [])
    event.currentTarget.value = ''
    enqueueFiles(files)
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setIsDragging(false)
    if (!canSelectFiles) return
    enqueueFiles(event.dataTransfer.files)
  }

  function onDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    if (canSelectFiles) setIsDragging(true)
  }

  function onDragLeave(event: DragEvent<HTMLDivElement>) {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setIsDragging(false)
    }
  }

  function cancelUpload(id: string) {
    const controller = controllersRef.current.get(id)
    if (controller) {
      updateItem(id, { status: 'cancelled', error: null })
      controller.abort()
      return
    }
    updateItem(id, { status: 'cancelled' })
  }

  function retryUpload(item: QueueItem) {
    settledNotifiedRef.current = false
    startedRef.current.delete(item.id)
    updateItem(item.id, {
      error: null,
      loaded: 0,
      progress: 0,
      status: 'queued',
      total: item.file.size,
    })
  }

  function clearFinished() {
    setQueue((current) => current.filter((item) => !isTerminal(item.status)))
  }

  const uploaderSurface = (
    <div className={cn('grid auto-rows-max content-start gap-4', variant === 'inline' ? 'p-4' : 'min-h-0 overflow-y-auto p-5')}>
      <Input
        accept={accept}
        className="hidden"
        multiple
        onChange={onInputChange}
        ref={inputRef}
        type="file"
      />

      <div
        className={cn(
          'rounded-md border border-dashed bg-muted/20 transition-colors',
          isDragging && 'border-primary bg-primary/5',
          !canSelectFiles && 'opacity-75',
        )}
        onDragLeave={onDragLeave}
        onDragOver={onDragOver}
        onDrop={onDrop}
      >
        <div
          className={cn(
            'flex flex-col items-center justify-center gap-3 px-6 py-8 text-center',
            variant === 'inline' ? 'min-h-64' : 'min-h-48',
          )}
        >
          <div className="flex size-12 items-center justify-center rounded-md bg-background text-muted-foreground shadow-sm">
            {configError ? (
              <IconAlertCircle className="size-6" />
            ) : (
              <IconUpload className="size-6" />
            )}
          </div>
          <div className="grid gap-1">
            <p className="text-sm font-medium text-foreground">
              {configError ? 'Uploader unavailable' : 'Upload files'}
            </p>
            <p className="text-xs text-muted-foreground">
              {configError ? configErrorMessage(configError) : `Max ${maxFileLabel} per file`}
            </p>
          </div>
          <Button
            className="active:scale-95"
            disabled={!canSelectFiles}
            onClick={openFilePicker}
            type="button"
          >
            <IconUpload className="size-4" />
            Browse Files
          </Button>
        </div>
      </div>

      {queue.length > 0 ? (
        <div className="min-h-0 rounded-md border" data-testid="library-upload-queue">
          <div className="flex items-center justify-between gap-3 border-b px-3 py-2">
            <p className="text-sm font-medium">Upload Queue</p>
            <Button
              disabled={!queue.some((item) => isTerminal(item.status))}
              onClick={clearFinished}
              size="sm"
              type="button"
              variant="ghost"
            >
              Clear
            </Button>
          </div>
          <ScrollArea
            className={variant === 'inline' ? 'max-h-80' : 'max-h-72'}
            viewportClassName={variant === 'inline' ? 'max-h-80' : 'max-h-72'}
          >
            <div className="grid gap-0" aria-live="polite">
              {queue.map((item) => (
                <QueueRow
                  item={item}
                  key={item.id}
                  onCancel={() => cancelUpload(item.id)}
                  onRetry={() => retryUpload(item)}
                />
              ))}
            </div>
          </ScrollArea>
        </div>
      ) : null}
    </div>
  )

  if (variant === 'inline') {
    return uploaderSurface
  }

  return (
    <Dialog onOpenChange={onOpenChange} open={open ?? false}>
      <DialogContent className="flex max-h-[min(760px,calc(100dvh-2rem))] flex-col gap-0 overflow-hidden p-0 sm:max-w-2xl">
        <DialogHeader className="shrink-0 border-b px-5 py-4">
          <DialogTitle>File Upload</DialogTitle>
          <DialogDescription>
            Drag and drop or browse. Files up to {maxFileLabel}.
          </DialogDescription>
        </DialogHeader>
        {uploaderSurface}
      </DialogContent>
    </Dialog>
  )
}

function QueueRow({
  item,
  onCancel,
  onRetry,
}: {
  item: QueueItem
  onCancel: () => void
  onRetry: () => void
}) {
  const active = !isTerminal(item.status)
  const failed = item.status === 'failed'
  const retryable =
    failed &&
    !item.error?.startsWith('File exceeds') &&
    !item.error?.startsWith('Batch limit')
  const progressValue = item.status === 'uploaded' ? 100 : item.progress

  return (
    <div className="grid gap-2 border-b px-3 py-3 last:border-b-0">
      <div className="flex min-w-0 items-start gap-3">
        <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
          {item.status === 'uploaded' ? <IconCheck className="size-4" /> : <IconFile className="size-4" />}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <p className="min-w-0 max-w-full truncate text-sm font-medium">{item.file.name}</p>
            <Badge variant={failed ? 'destructive' : item.status === 'uploaded' ? 'secondary' : 'outline'}>
              {statusLabel(item.status)}
            </Badge>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>{formatBytes(item.file.size)}</span>
            {active ? (
              <>
                <span aria-hidden="true">/</span>
                <span>{formatBytes(item.loaded)} sent</span>
              </>
            ) : null}
          </div>
          {item.error ? <p className="mt-1 text-xs text-destructive">{item.error}</p> : null}
        </div>
        <TooltipProvider>
          <div className="flex shrink-0 items-center gap-1">
            {retryable || item.status === 'cancelled' ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    aria-label={`Retry ${item.file.name}`}
                    onClick={onRetry}
                    size="icon-xs"
                    type="button"
                    variant="ghost"
                  >
                    <IconRefresh className="size-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Retry</TooltipContent>
              </Tooltip>
            ) : null}
            {active ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    aria-label={`Cancel ${item.file.name}`}
                    onClick={onCancel}
                    size="icon-xs"
                    type="button"
                    variant="ghost"
                  >
                    <IconX className="size-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Cancel</TooltipContent>
              </Tooltip>
            ) : null}
          </div>
        </TooltipProvider>
      </div>
      {active || item.status === 'uploaded' ? (
        <Progress aria-label={`${item.file.name} upload progress`} value={progressValue} />
      ) : null}
    </div>
  )
}
