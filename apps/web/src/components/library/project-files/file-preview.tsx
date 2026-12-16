import { ArrowLeft } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/cn'
import type { LibraryAsset } from '@/lib/library-api'
import { FilePreviewActions } from './file-preview-actions'
import { FilePreviewBody } from './file-preview-body'
import { getFileIcon } from './file-icons'
import { basename } from './file-paths'
import { getFileKind } from './file-types'
import { loadStrategyFor } from './preview-load'
import { usePreviewContent, type PreviewScope } from './use-preview-content'

/* Adapted from OpenAgents workspace/frontend/components/files/file-preview.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 mounts an in-place, read-only reader inside Project Library's shell:
 * Back returns to the existing list; there is no donor folder trail, delete,
 * share, edit or sibling navigation. See
 * apps/web/third-party/openagents/project-files/PROVENANCE.md. */

export function FilePreview({
  scope,
  asset,
  onBack,
  onDownload,
  showHeader = true,
}: {
  scope: PreviewScope
  asset: LibraryAsset
  onBack?: () => void
  onDownload: (asset: LibraryAsset) => void
  /** False when a dock tab strip/header already carries the filename and actions. */
  showHeader?: boolean
}) {
  const kind = getFileKind(asset.mime_type, asset.filename)
  const strategy = loadStrategyFor(kind, asset.mime_type, asset.filename)
  const preview = usePreviewContent(scope, asset, kind, strategy)
  const displayName = basename(asset.filename)

  return (
    <div
      className={cn(
        'flex min-w-0 flex-col',
        showHeader ? 'min-h-[30rem] flex-1' : 'h-full min-h-0 flex-1',
      )}
      data-testid="project-file-preview"
      data-file-kind={kind}
      data-preview-chrome={showHeader ? 'header' : 'dock'}
    >
      {showHeader ? (
      <div className="flex min-h-12 shrink-0 items-center gap-2 border-b border-border px-2 py-1.5">
        <Button
          variant="ghost"
          size="icon-sm"
          type="button"
          onClick={onBack}
          aria-label="Back to Project Files"
          title="Back to Project Files"
          className="shrink-0 text-muted-foreground"
          data-testid="project-file-preview-back"
        >
          <ArrowLeft />
        </Button>
        <div className="flex min-w-0 flex-1 items-center gap-1.5 px-1">
          {getFileIcon(asset.mime_type, asset.filename)}
          <p className="truncate text-sm font-medium text-foreground" title={asset.filename}>
            {displayName}
          </p>
        </div>
        <FilePreviewActions
          asset={asset}
          onDownload={() => onDownload(asset)}
        />
      </div>
      ) : null}
      <div
        className={cn(
          'min-h-0 flex-1',
          kind === 'image' || kind === 'pdf' ? 'overflow-hidden' : 'overflow-auto',
        )}
      >
        <FilePreviewBody
          scope={scope}
          asset={asset}
          kind={kind}
          strategy={strategy}
          preview={preview}
          onDownload={() => onDownload(asset)}
        />
      </div>
    </div>
  )
}
