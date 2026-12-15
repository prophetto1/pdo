import { useRef } from 'react'

import { IconTooltip } from '@/components/ui/icon-tooltip'
import { cn } from '@/lib/cn'

export type WorkspaceCreateKind = 'file' | 'directory'

/** Phosphor Regular FilePlus — 16px; fill follows button text color. */
function FilePlusIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden
      className={cn('size-4 shrink-0', className)}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M213.66,82.34l-56-56A8,8,0,0,0,152,24H56A16,16,0,0,0,40,40V216a16,16,0,0,0,16,16H200a16,16,0,0,0,16-16V88A8,8,0,0,0,213.66,82.34ZM160,51.31,188.69,80H160ZM200,216H56V40h88V88a8,8,0,0,0,8,8h48V216Zm-40-64a8,8,0,0,1-8,8H136v16a8,8,0,0,1-16,0V160H104a8,8,0,0,1,0-16h16V128a8,8,0,0,1,16,0v16h16A8,8,0,0,1,160,152Z" />
    </svg>
  )
}

/** Phosphor Regular FolderPlus — 16px; fill follows button text color. */
function FolderPlusIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden
      className={cn('size-4 shrink-0', className)}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M216,72H130.67L102.93,51.2a16.12,16.12,0,0,0-9.6-3.2H40A16,16,0,0,0,24,64V200a16,16,0,0,0,16,16H216.89A15.13,15.13,0,0,0,232,200.89V88A16,16,0,0,0,216,72Zm0,128H40V64H93.33L123.2,86.4A8,8,0,0,0,128,88h88Zm-56-56a8,8,0,0,1-8,8H136v16a8,8,0,0,1-16,0V152H104a8,8,0,0,1,0-16h16V120a8,8,0,0,1,16,0v16h16A8,8,0,0,1,160,144Z" />
    </svg>
  )
}

/** Phosphor Regular UploadSimple — 16px; fill follows button text color. */
function UploadIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden
      className={cn('size-4 shrink-0', className)}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M224,144v64a8,8,0,0,1-8,8H40a8,8,0,0,1-8-8V144a8,8,0,0,1,16,0v56H208V144a8,8,0,0,1,16,0ZM93.66,77.66,120,51.31V144a8,8,0,0,0,16,0V51.31l26.34,26.35a8,8,0,0,0,11.32-11.32l-40-40a8,8,0,0,0-11.32,0l-40,40A8,8,0,0,0,93.66,77.66Z" />
    </svg>
  )
}

const actionButtonClassName =
  'flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40'

export function WorkspaceFileActions({
  disabled,
  error,
  onBeginCreate,
  onFiles,
  progress,
  rootName,
  targetPath,
}: {
  disabled: boolean
  error?: string | null
  onBeginCreate: (kind: WorkspaceCreateKind) => void
  onFiles: (files: File[]) => void
  progress?: {
    completed: number
    current: number | null
    failed: number
    remaining: number
    running: boolean
    total: number
    onCancel: () => void
    onRetry: () => void
  }
  rootName: string
  targetPath: string
}) {
  const inputRef = useRef<HTMLInputElement | null>(null)

  const targetLabel = targetPath || rootName
  return (
    <div
      className="w-full min-w-0 shrink-0 border-b border-border/25"
      data-testid="workspace-file-actions"
    >
      {/* Path left; three actions pinned to the far right edge of this row. */}
      <div className="grid min-h-8 w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 px-2 py-0.5">
        <span
          className="min-w-0 truncate text-left text-xs text-muted-foreground"
          data-testid="workspace-file-actions-target"
          title={targetLabel}
        >
          {targetLabel}
        </span>
        <div
          className="col-start-2 flex shrink-0 items-center justify-end gap-0.5 justify-self-end"
          data-testid="workspace-file-actions-icons"
          role="group"
          aria-label="File actions"
        >
          <IconTooltip label={`New file in ${targetLabel}`}>
            <button
              aria-label={`New file in ${targetLabel}`}
              className={actionButtonClassName}
              disabled={disabled}
              onClick={() => onBeginCreate('file')}
              type="button"
            >
              <FilePlusIcon />
            </button>
          </IconTooltip>
          <IconTooltip label={`New folder in ${targetLabel}`}>
            <button
              aria-label={`New folder in ${targetLabel}`}
              className={actionButtonClassName}
              disabled={disabled}
              onClick={() => onBeginCreate('directory')}
              type="button"
            >
              <FolderPlusIcon />
            </button>
          </IconTooltip>
          <IconTooltip label={`Add files to ${targetLabel}`}>
            <button
              aria-label={`Add files to ${targetLabel}`}
              className={actionButtonClassName}
              disabled={disabled}
              onClick={() => {
                if (!inputRef.current) return
                inputRef.current.value = ''
                inputRef.current.click()
              }}
              type="button"
            >
              <UploadIcon />
            </button>
          </IconTooltip>
        </div>
        <input
          className="sr-only"
          data-testid="workspace-add-files-input"
          multiple
          onChange={(event) => {
            const files = Array.from(event.currentTarget.files ?? [])
            event.currentTarget.value = ''
            if (files.length) onFiles(files)
          }}
          ref={inputRef}
          type="file"
        />
      </div>
      {progress?.total ? (
        <div className="flex min-h-7 items-center gap-2 px-2 py-1 text-[10px] text-muted-foreground">
          <span className="min-w-0 flex-1 truncate">
            {progress.running && progress.current !== null
              ? `Adding ${progress.current + 1} of ${progress.total}`
              : `${progress.completed} added, ${progress.failed} failed, ${progress.remaining} remaining`}
          </span>
          {progress.running ? (
            <button className="hover:text-foreground" onClick={progress.onCancel} type="button">
              Cancel Current
            </button>
          ) : progress.failed || progress.remaining ? (
            <button className="hover:text-foreground" onClick={progress.onRetry} type="button">
              Retry Remaining
            </button>
          ) : null}
        </div>
      ) : null}
      {error ? (
        <p className="px-2 pb-1 text-[10px] text-destructive" role="alert">{error}</p>
      ) : null}
    </div>
  )
}
