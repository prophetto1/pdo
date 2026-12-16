import { useRef, useState } from 'react'
import {
  FlipHorizontal,
  ImageOff,
  Maximize2,
  RotateCw,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia } from '@/components/ui/empty'
import { Spinner } from '@/components/ui/spinner'
import { cn } from '@/lib/cn'
import { basename } from './file-paths'
import { getFileTypeMeta } from './file-types'
import { MAX_ZOOM, MIN_ZOOM, MODE_LABELS, ZOOM_STEP, useImageFit } from './image-fit'
import { ViewerFooter, ViewerToolbar } from './viewer-chrome'

/* Adapted from OpenAgents workspace/frontend/components/files/image-stage.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 keeps the toolbar/canvas/footer and fit math; sibling navigation and
 * donor tooltip/i18n wrappers are removed, labels are PDO literals.
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

/**
 * The image stage: a toolbar, a canvas that scrolls, and a status line.
 *
 * Zoom is a percentage of the image's own pixels — 100% means one image pixel
 * per screen pixel. The fit modes are zoom values rather than separate
 * rendering modes, which is what lets the canvas scroll correctly.
 */
export function ImageStage({
  src,
  filename,
  contentType,
}: {
  src: string
  filename: string
  contentType: string
}) {
  const canvasRef = useRef<HTMLDivElement>(null)
  const [natural, setNatural] = useState<{ width: number; height: number } | null>(null)
  /** Total degrees turned, not the angle it lands on — counting up keeps every
   * press the same short turn in the same direction. */
  const [rotation, setRotation] = useState(0)
  const [flipped, setFlipped] = useState(false)
  const [failed, setFailed] = useState(false)
  const { label } = getFileTypeMeta(contentType, filename)

  const loaded = natural !== null
  const heading = rotation % 360
  const { zoom, mode, changeZoom, cycleMode } = useImageFit(canvasRef, natural, rotation)

  return (
    <div className="flex h-full flex-col">
      <div className="flex min-h-0 flex-1 flex-col">
        <ViewerToolbar
          left={
            <>
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                onClick={() => changeZoom(-ZOOM_STEP)}
                disabled={!loaded || zoom <= MIN_ZOOM}
                aria-label="Zoom out"
                title="Zoom out"
                className="text-muted-foreground"
              >
                <ZoomOut />
              </Button>
              <span className="w-12 text-center text-xs tabular-nums text-muted-foreground">
                {loaded ? `${Math.round(zoom * 100)}%` : '—'}
              </span>
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                onClick={() => changeZoom(ZOOM_STEP)}
                disabled={!loaded || zoom >= MAX_ZOOM}
                aria-label="Zoom in"
                title="Zoom in"
                className="text-muted-foreground"
              >
                <ZoomIn />
              </Button>

              <Button
                variant="ghost"
                size="sm"
                type="button"
                onClick={cycleMode}
                disabled={!loaded}
                aria-label={`Sizing mode: ${MODE_LABELS[mode]}`}
                className="ms-1 text-muted-foreground"
              >
                <Maximize2 data-icon="inline-start" />
                {MODE_LABELS[mode]}
              </Button>
            </>
          }
          right={
            <>
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                onClick={() => setRotation((r) => r + 90)}
                disabled={!loaded}
                aria-label="Rotate 90 degrees"
                title="Rotate 90 degrees"
                className="text-muted-foreground"
              >
                <RotateCw />
              </Button>
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                onClick={() => setFlipped((f) => !f)}
                disabled={!loaded}
                aria-label="Flip horizontally"
                title="Flip horizontally"
                aria-pressed={flipped}
                className={cn('text-muted-foreground', flipped && 'text-foreground')}
              >
                <FlipHorizontal />
              </Button>
            </>
          }
        />

        <div ref={canvasRef} className="relative flex-1 overflow-auto bg-muted/30">
          {/* `w-max min-w-full` is what makes a zoomed-in picture reachable:
              the wrapper grows to the image rather than centring it inside a
              box the image is already wider than. */}
          <div className="flex h-max min-h-full w-max min-w-full items-center justify-center p-6">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={src}
              alt={basename(filename)}
              onLoad={(e) =>
                setNatural({
                  width: e.currentTarget.naturalWidth,
                  height: e.currentTarget.naturalHeight,
                })
              }
              onError={() => setFailed(true)}
              style={{
                width: natural ? `${Math.round(natural.width * zoom)}px` : undefined,
                transform: `rotate(${rotation}deg) scaleX(${flipped ? -1 : 1})`,
              }}
              className={cn(
                'max-w-none rounded shadow-sm transition-transform duration-150',
                !loaded && 'invisible',
              )}
            />
          </div>

          {!loaded && !failed && (
            <div className="pointer-events-none absolute inset-0 grid place-items-center">
              <Spinner className="size-6 text-muted-foreground" />
            </div>
          )}

          {failed && (
            <Empty className="absolute inset-0">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <ImageOff />
                </EmptyMedia>
                <EmptyDescription>This image couldn&apos;t be loaded.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}
        </div>
      </div>

      <ViewerFooter
        left={label}
        center={
          failed
            ? 'Image unavailable'
            : loaded
              ? `${Math.round(zoom * 100)}% · ${heading}° · ${MODE_LABELS[mode]}`
              : 'Loading'
        }
        right={natural ? `${natural.width} × ${natural.height} px` : undefined}
      />
    </div>
  )
}
