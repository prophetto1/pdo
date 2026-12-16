import { useMemo } from 'react'
import { Download } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { getFileIconLarge } from './file-icons'
import { getFileTypeMeta } from './file-types'

/* Adapted from OpenAgents workspace/frontend/components/files/preview-stages.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 keeps TextStage and UnsupportedStage; MarkdownEditStage is omitted
 * because P1 is read-only. The rendered line count is capped so a text asset
 * under the byte limit cannot still create an enormous DOM; the truncation
 * notice points to Download for the rest.
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

export const MAX_RENDERED_TEXT_LINES = 2000

/** Plain text and source: line numbers, no wrapping, no highlighting. */
export function TextStage({ content }: { content: string }) {
  const allLines = useMemo(() => content.replace(/\n$/, '').split('\n'), [content])
  const lines = allLines.slice(0, MAX_RENDERED_TEXT_LINES)
  const truncated = allLines.length > lines.length

  return (
    <div className="flex min-h-full flex-col" data-testid="text-stage">
      <div className="flex flex-1 font-mono text-xs leading-5">
        <div
          aria-hidden
          className="sticky left-0 shrink-0 border-r bg-muted/30 px-2.5 py-4 text-right text-muted-foreground/60 tabular-nums select-none"
        >
          {lines.map((_, i) => (
            <div key={i}>{i + 1}</div>
          ))}
        </div>
        <pre
          className="flex-1 px-3 py-4 whitespace-pre text-foreground"
          data-testid="text-stage-lines"
          data-rendered-lines={lines.length}
        >
          {lines.map((line, i) => (
            <div key={i}>{line || '\u200b'}</div>
          ))}
        </pre>
      </div>
      {truncated && (
        <p
          className="border-t bg-muted/30 px-3 py-2 font-sans text-xs text-muted-foreground"
          data-testid="text-stage-truncated"
        >
          Showing first {lines.length} of {allLines.length} lines — download this file to see the rest.
        </p>
      )}
    </div>
  )
}

/** Everything we can't render in the browser — unsupported Office formats,
 * archives, binaries, SVG/HTML. Named, typed, and one click from download. */
export function UnsupportedStage({
  filename,
  contentType,
  reason,
  onDownload,
}: {
  filename: string
  contentType: string
  reason?: string
  onDownload: () => void
}) {
  const { color, label } = getFileTypeMeta(contentType, filename)

  return (
    <Empty className="h-full">
      <EmptyHeader>
        <EmptyMedia>
          <div
            className="flex size-20 items-center justify-center rounded-2xl"
            style={{ background: `color-mix(in oklab, ${color} 14%, transparent)` }}
          >
            {getFileIconLarge(contentType, filename)}
          </div>
        </EmptyMedia>
        <EmptyTitle>{label}</EmptyTitle>
        <EmptyDescription>
          {reason ?? "This file can't be previewed in the browser — download it to open it."}
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button variant="outline" size="sm" type="button" onClick={onDownload}>
          <Download data-icon="inline-start" />
          Download
        </Button>
      </EmptyContent>
    </Empty>
  )
}
