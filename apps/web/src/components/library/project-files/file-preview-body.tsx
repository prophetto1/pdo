import { Spinner } from '@/components/ui/spinner'
import type { LibraryAsset } from '@/lib/library-api'
import { DocxStage } from './docx-stage'
import { basename } from './file-paths'
import type { FileKind } from './file-types'
import { ImageStage } from './image-stage'
import { MarkdownContent } from './markdown-content'
import type { LoadStrategy } from './preview-load'
import { TextStage, UnsupportedStage } from './preview-stages'
import { SheetStage, delimiterFor } from './sheet-stage'
import type { PreviewScope, usePreviewContent } from './use-preview-content'

/* Adapted from OpenAgents workspace/frontend/components/files/file-preview-body.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 renders only core read-only formats: Markdown (PDO Streamdown wrapper),
 * DOCX (Mammoth + sanitized sandbox), PDF (blob iframe), text/code, CSV/TSV
 * and raster images. XLSX, HTML/SVG, audio, video, web projects and live
 * previews fall back to UnsupportedStage with Download.
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

const DOCX_ONLY_REASON = 'Only .docx documents can be previewed — download this file to open it.'
const SHEET_FALLBACK_REASON =
  "This spreadsheet format can't be rendered in the browser — download it to open it in a spreadsheet app."
const NON_RASTER_IMAGE_REASON = 'This image format can only be downloaded, not previewed inline.'

/** The stage for an open asset — whichever renderer its kind calls for. */
export function FilePreviewBody({
  scope,
  asset,
  kind,
  strategy,
  preview,
  onDownload,
}: {
  scope: PreviewScope
  asset: LibraryAsset
  kind: FileKind
  strategy: LoadStrategy
  preview: ReturnType<typeof usePreviewContent>
  onDownload: () => void
}) {
  const { contentType, filename } = { contentType: asset.mime_type, filename: asset.filename }
  const { content, blobUrl, loading, error } = preview

  if (loading || (
    !error &&
    ((strategy === 'text' && kind !== 'doc' && content === null) ||
      (strategy === 'blob' && blobUrl === null))
  )) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner className="size-6 text-muted-foreground" />
      </div>
    )
  }

  if (error) {
    return (
      <UnsupportedStage
        filename={filename}
        contentType={contentType}
        reason={error}
        onDownload={onDownload}
      />
    )
  }

  switch (kind) {
    case 'image':
      if (strategy === 'blob' && blobUrl) {
        return (
          <ImageStage
            key={blobUrl}
            src={blobUrl}
            filename={filename}
            contentType={contentType}
          />
        )
      }
      return (
        <UnsupportedStage
          filename={filename}
          contentType={contentType}
          reason={NON_RASTER_IMAGE_REASON}
          onDownload={onDownload}
        />
      )

    case 'doc':
      if (/\.docx$/i.test(filename)) {
        return (
          <DocxStage
            key={asset.id}
            organizationPublicId={scope.organizationPublicId}
            projectPublicId={scope.projectPublicId}
            assetId={asset.id}
            filename={basename(filename)}
            size={asset.byte_size}
            onDownload={onDownload}
          />
        )
      }
      return (
        <UnsupportedStage
          filename={filename}
          contentType={contentType}
          reason={DOCX_ONLY_REASON}
          onDownload={onDownload}
        />
      )

    case 'pdf':
      return blobUrl ? (
        <iframe
          src={blobUrl}
          title={basename(filename)}
          className="h-full w-full border-0"
        />
      ) : null

    case 'markdown':
      if (content === null) return null
      return (
        <div className="mx-auto max-w-3xl p-5 text-sm">
          <MarkdownContent content={content} />
        </div>
      )

    case 'sheet': {
      const delimiter = delimiterFor(contentType, filename)
      if (delimiter && content !== null) {
        return <SheetStage content={content} delimiter={delimiter} />
      }
      return (
        <UnsupportedStage
          filename={filename}
          contentType={contentType}
          reason={SHEET_FALLBACK_REASON}
          onDownload={onDownload}
        />
      )
    }

    case 'text':
    case 'code':
      return content === null ? null : <TextStage content={content} />

    default:
      return (
        <UnsupportedStage
          filename={filename}
          contentType={contentType}
          onDownload={onDownload}
        />
      )
  }
}
