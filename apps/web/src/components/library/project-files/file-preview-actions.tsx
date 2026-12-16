import { Download } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { LibraryAsset } from '@/lib/library-api'
import { getFileTypeMeta } from './file-types'

/* Adapted from OpenAgents workspace/frontend/components/files/file-preview-actions.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 is read-only: metadata plus Download only; share, visibility, edit,
 * open-in-new-tab and delete actions are intentionally omitted.
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`
}

/** Metadata and the open file's read-only header action. */
export function FilePreviewActions({
  asset,
  onDownload,
}: {
  asset: LibraryAsset
  onDownload: () => void
}) {
  const { label } = getFileTypeMeta(asset.mime_type, asset.filename)
  const source = (asset.source_type || 'file').replaceAll('_', ' ')

  return (
    <>
      <span className="hidden max-w-105 truncate text-xs text-muted-foreground lg:inline">
        {formatBytes(asset.byte_size)} · {label} · {source}
      </span>
      <Button
        variant="ghost"
        size="icon-sm"
        type="button"
        onClick={onDownload}
        aria-label="Download"
        title="Download"
        className="text-muted-foreground"
        data-testid="project-file-preview-download"
      >
        <Download />
      </Button>
    </>
  )
}
