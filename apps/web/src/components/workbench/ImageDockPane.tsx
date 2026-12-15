'use client'

import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import {
  IconAlertTriangle,
  IconChevronLeft,
  IconChevronRight,
  IconFolderOpen,
  IconLoader2,
  IconPhoto,
  IconRefresh,
  IconRestore,
} from '@tabler/icons-react'
import useEmblaCarousel from 'embla-carousel-react'

import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { DockWorkspace } from '@/components/workbench/DockWorkspace'
import { useImageDock } from '@/hooks/use-image-dock'
import { cn } from '@/lib/cn'
import { errorMessage } from '@/lib/pdo-api'
import { imageDockContentUrl, type ImageDockItem } from '@/lib/image-dock-api'
import type { ClientSessionScope } from '@/lib/session-scope'

type ImageDockPaneProps = {
  headerNavigation: ReactNode
  scope: ClientSessionScope
}

const EMPTY_IMAGE_ITEMS: ImageDockItem[] = []
const INVENTORY_ROW_HEIGHT = 58
const INVENTORY_OVERSCAN = 8

function formatBytes(value: number) {
  if (!Number.isFinite(value) || value < 0) return 'Unknown size'
  if (value < 1024) return `${value} B`
  const units = ['KB', 'MB', 'GB']
  let amount = value / 1024
  let unit = units[0]
  for (let index = 1; index < units.length && amount >= 1024; index += 1) {
    amount /= 1024
    unit = units[index]
  }
  return `${amount >= 10 ? amount.toFixed(0) : amount.toFixed(1)} ${unit}`
}

function imageVersionKey(locationRevision: string, item: ImageDockItem) {
  return `${locationRevision}:${item.image_id}:${item.modified_at}:${item.byte_size}`
}

function ImagePlaceholder({ message }: { message: string }) {
  return (
    <div className="flex h-full min-h-44 w-full flex-col items-center justify-center gap-2 px-6 text-center text-muted-foreground">
      <IconPhoto aria-hidden="true" className="size-8 opacity-50" stroke={1.5} />
      <p className="max-w-sm text-pretty text-xs leading-5">{message}</p>
    </div>
  )
}

function InventorySidebar({
  activeImageId,
  emptyMessage,
  items,
  locationRevision,
  onSelect,
  scope,
}: {
  activeImageId: string | null
  emptyMessage: string
  items: ImageDockItem[]
  locationRevision: string
  onSelect: (imageId: string, index: number) => void
  scope: ClientSessionScope
}) {
  const listRef = useRef<HTMLDivElement>(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [viewportHeight, setViewportHeight] = useState(0)

  useEffect(() => {
    const element = listRef.current
    if (!element) return
    const updateHeight = () => setViewportHeight(element.clientHeight)
    updateHeight()
    const observer = new ResizeObserver(updateHeight)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const element = listRef.current
    const activeIndex = items.findIndex((item) => item.image_id === activeImageId)
    if (!element || activeIndex < 0) return
    const rowTop = activeIndex * INVENTORY_ROW_HEIGHT
    const rowBottom = rowTop + INVENTORY_ROW_HEIGHT
    if (rowTop < element.scrollTop) element.scrollTo({ top: rowTop })
    else if (rowBottom > element.scrollTop + element.clientHeight) {
      element.scrollTo({ top: rowBottom - element.clientHeight })
    }
  }, [activeImageId, items])

  if (items.length === 0) {
    return (
      <div className="min-h-0 flex-1 px-3 py-6 text-pretty text-xs leading-5 text-muted-foreground">
        {emptyMessage}
      </div>
    )
  }

  const startIndex = Math.max(
    0,
    Math.floor(scrollTop / INVENTORY_ROW_HEIGHT) - INVENTORY_OVERSCAN,
  )
  const visibleRows = Math.ceil(viewportHeight / INVENTORY_ROW_HEIGHT) + (INVENTORY_OVERSCAN * 2)
  const endIndex = Math.min(items.length, startIndex + Math.max(visibleRows, 20))

  return (
    <div
      className="min-h-0 flex-1 overflow-y-auto"
      data-testid="image-dock-inventory"
      onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
      ref={listRef}
    >
      <div className="relative" style={{ height: items.length * INVENTORY_ROW_HEIGHT }}>
      {items.slice(startIndex, endIndex).map((item, offset) => {
        const index = startIndex + offset
        const selected = item.image_id === activeImageId
        return (
          <button
            aria-current={selected ? 'true' : undefined}
            aria-posinset={index + 1}
            aria-setsize={items.length}
            className={cn(
              'group absolute left-1.5 right-1.5 flex items-center gap-2 rounded-md px-1.5 py-1 text-left outline-none transition-transform active:scale-[0.98]',
              'focus-visible:ring-2 focus-visible:ring-ring/60',
              selected
                ? 'bg-accent text-accent-foreground shadow-sm'
                : 'text-muted-foreground [@media(hover:hover)]:hover:bg-muted/70 [@media(hover:hover)]:hover:text-foreground',
            )}
            key={item.image_id}
            onClick={() => onSelect(item.image_id, index)}
            style={{ height: INVENTORY_ROW_HEIGHT - 2, top: index * INVENTORY_ROW_HEIGHT }}
            tabIndex={selected ? 0 : -1}
            title={item.name}
            type="button"
          >
            <span className="flex size-11 shrink-0 items-center justify-center overflow-hidden rounded bg-background/80 shadow-sm ring-1 ring-foreground/10">
              {item.readable ? (
                <img
                  alt=""
                  className="size-full object-cover"
                  height={44}
                  loading="lazy"
                  src={imageDockContentUrl(scope, item.image_id, locationRevision)}
                  width={44}
                />
              ) : (
                <IconPhoto aria-hidden="true" className="size-5 opacity-50" stroke={1.5} />
              )}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-foreground">{item.name}</span>
              <span className="mt-0.5 block truncate text-[10px] tabular-nums opacity-75">
                {formatBytes(item.byte_size)}{item.readable ? '' : ' · too large'}
              </span>
            </span>
          </button>
        )
      })}
      </div>
    </div>
  )
}

export function ImageDockPane({ headerNavigation, scope }: ImageDockPaneProps) {
  const {
    inventory,
    inventoryError,
    isInventoryLoading,
    isLocationLoading,
    isResetting,
    isSelecting,
    location,
    locationError,
    pickError,
    refresh: refreshDock,
    refreshInventory,
    resetError,
    resetFolder,
    selectFolder,
    watchMessage,
    watchState,
  } = useImageDock(scope)
  const inventoryMatchesLocation = Boolean(
    location
    && inventory
    && location.availability === 'available'
    && inventory.location.location_revision === location.location_revision,
  )
  const items = inventoryMatchesLocation ? inventory?.items ?? EMPTY_IMAGE_ITEMS : EMPTY_IMAGE_ITEMS
  const contentLocationRevision = inventoryMatchesLocation
    ? inventory?.location.location_revision ?? ''
    : ''
  const [isImageListOpen, setIsImageListOpen] = useState(false)
  const [activeImageId, setActiveImageId] = useState<string | null>(null)
  const [decodeFailures, setDecodeFailures] = useState<Set<string>>(() => new Set())
  const decodeRefreshesRef = useRef<Set<string>>(new Set())
  const imageVersionKeys = useMemo(
    () => new Set(items.map((item) => imageVersionKey(contentLocationRevision, item))),
    [contentLocationRevision, items],
  )
  const currentVersionKeysRef = useRef(imageVersionKeys)
  currentVersionKeysRef.current = imageVersionKeys
  const refresh = useCallback(async () => {
    setDecodeFailures(new Set<string>())
    decodeRefreshesRef.current.clear()
    await refreshDock()
  }, [refreshDock])
  const [viewportRef, emblaApi] = useEmblaCarousel({ loop: false, skipSnaps: false })
  const pointerOrigin = useRef<{ x: number; y: number } | null>(null)
  const pointerDragged = useRef(false)
  const previousItemsRef = useRef<ImageDockItem[]>([])
  const previousLocationIdentityRef = useRef<string | null>(null)

  useEffect(() => {
    setDecodeFailures((current) => {
      const retained = new Set(
        [...current].filter((versionKey) => imageVersionKeys.has(versionKey)),
      )
      return retained.size === current.size ? current : retained
    })
    for (const versionKey of decodeRefreshesRef.current) {
      if (!imageVersionKeys.has(versionKey)) decodeRefreshesRef.current.delete(versionKey)
    }
  }, [imageVersionKeys])

  const activeIndex = useMemo(
    () => items.findIndex((item) => item.image_id === activeImageId),
    [activeImageId, items],
  )
  const activeItem = activeIndex >= 0 ? items[activeIndex] : null
  const carouselItems = useMemo(() => {
    if (activeIndex < 0 || items.length === 0) return []
    if (items.length === 1) {
      return [{ item: items[0], slot: 'current' as const }]
    }
    return [
      {
        item: items[(activeIndex - 1 + items.length) % items.length],
        slot: 'previous' as const,
      },
      { item: items[activeIndex], slot: 'current' as const },
      {
        item: items[(activeIndex + 1) % items.length],
        slot: 'next' as const,
      },
    ]
  }, [activeIndex, items])
  const carouselCenterIndex = carouselItems.length > 1 ? 1 : 0
  const visiblePath = location?.display_path || location?.display_name || 'Project repository root'
  const requestError = pickError ?? resetError ?? locationError ?? inventoryError
  const locationIdentity = location
    ? `${location.location_revision}:${location.availability}`
    : 'loading'

  useEffect(() => {
    const previousItems = previousItemsRef.current
    const locationChanged = previousLocationIdentityRef.current !== locationIdentity
    setActiveImageId((current) => {
      if (locationChanged) return items[0]?.image_id ?? null
      if (current && items.some((item) => item.image_id === current)) return current
      const previousIndex = current
        ? previousItems.findIndex((item) => item.image_id === current)
        : -1
      if (previousIndex >= 0) {
        return items[Math.min(previousIndex, items.length - 1)]?.image_id ?? null
      }
      return items[0]?.image_id ?? null
    })
    previousItemsRef.current = items
    previousLocationIdentityRef.current = locationIdentity
  }, [items, locationIdentity])

  useEffect(() => {
    if (!emblaApi) return
    emblaApi.reInit({ loop: false, skipSnaps: false })
    emblaApi.scrollTo(carouselCenterIndex, true)
  }, [carouselCenterIndex, carouselItems, emblaApi])

  useEffect(() => {
    if (!emblaApi) return
    const syncSelection = () => {
      const selected = carouselItems[emblaApi.selectedScrollSnap()]?.item
      if (selected) setActiveImageId(selected.image_id)
    }
    emblaApi.on('select', syncSelection)
    return () => {
      emblaApi.off('select', syncSelection)
    }
  }, [carouselItems, emblaApi])

  const previous = useCallback(() => {
    if (items.length < 2) return
    if (emblaApi) emblaApi.scrollPrev()
    else setActiveImageId(items[(activeIndex - 1 + items.length) % items.length]?.image_id ?? null)
  }, [activeIndex, emblaApi, items])
  const next = useCallback(() => {
    if (items.length < 2) return
    if (emblaApi) emblaApi.scrollNext()
    else setActiveImageId(items[(activeIndex + 1) % items.length]?.image_id ?? null)
  }, [activeIndex, emblaApi, items])
  const selectImage = useCallback((imageId: string, _index: number) => {
    setActiveImageId(imageId)
  }, [])
  const handleViewerKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowLeft') {
      event.preventDefault()
      previous()
    } else if (event.key === 'ArrowRight') {
      event.preventDefault()
      next()
    }
  }, [next, previous])
  const handlePointerDown = useCallback((event: PointerEvent<HTMLDivElement>) => {
    pointerOrigin.current = { x: event.clientX, y: event.clientY }
    pointerDragged.current = false
  }, [])
  const handlePointerMove = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const origin = pointerOrigin.current
    if (!origin) return
    if (Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > 6) {
      pointerDragged.current = true
    }
  }, [])

  const sidebar = (
    <div
      className="flex h-full min-h-0 flex-col bg-muted/20"
      data-testid="image-dock-list-panel"
      id="image-dock-list-panel"
    >
      <div className="flex h-8 shrink-0 items-center justify-between gap-2 px-2 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
        <span>Images</span>
        <span className="tabular-nums">{items.length}</span>
      </div>
      <InventorySidebar
        activeImageId={activeImageId}
        emptyMessage={
          location?.availability === 'unavailable'
            ? 'The selected folder is unavailable on this host.'
            : 'No supported images are directly inside this folder.'
        }
        items={items}
        locationRevision={contentLocationRevision}
        onSelect={selectImage}
        scope={scope}
      />
    </div>
  )

  const main = (
    <div className="flex h-full min-h-0 flex-col bg-background" data-testid="image-dock-pane">
      <div className="flex h-8 shrink-0 items-center gap-1 border-b border-border px-2">
        <div className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={visiblePath}>
          {visiblePath || 'Project images'}
        </div>
        <IconTooltip label={`Live updates ${watchState}`}>
          <span
            aria-label={`Live updates ${watchState}`}
            className={cn(
              'size-1.5 shrink-0 rounded-full',
              watchState === 'open'
                ? 'bg-emerald-500'
                : watchState === 'connecting'
                  ? 'bg-amber-500'
                  : 'bg-muted-foreground/50',
            )}
          />
        </IconTooltip>
        <IconTooltip label={isImageListOpen ? 'Hide image list' : 'Show image list'}>
          <Button
            aria-controls="image-dock-list-panel"
            aria-expanded={isImageListOpen}
            aria-label={isImageListOpen ? 'Hide image list' : 'Show image list'}
            className={cn(
              'size-7 shrink-0 rounded-sm text-muted-foreground',
              isImageListOpen && 'bg-muted text-foreground',
            )}
            onClick={() => setIsImageListOpen((current) => !current)}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <IconPhoto aria-hidden="true" className="size-4" stroke={1.5} />
          </Button>
        </IconTooltip>
        <IconTooltip label="Select folder">
          <Button
            aria-label="Select image folder"
            className="size-7 shrink-0 rounded-sm text-muted-foreground"
            disabled={isSelecting || isResetting}
            onClick={() => void selectFolder()}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            {isSelecting
              ? <IconLoader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />
              : <IconFolderOpen aria-hidden="true" className="size-4" stroke={1.5} />}
          </Button>
        </IconTooltip>
        {location?.resettable ? (
          <IconTooltip label="Reset to project root">
            <Button
              aria-label="Reset image folder to project root"
              className="size-7 shrink-0 rounded-sm text-muted-foreground"
              disabled={isResetting || isSelecting}
              onClick={() => void resetFolder()}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              {isResetting
                ? <IconLoader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />
                : <IconRestore aria-hidden="true" className="size-4" stroke={1.5} />}
            </Button>
          </IconTooltip>
        ) : null}
        <IconTooltip label="Refresh">
          <Button
            aria-label="Refresh image folder"
            className="size-7 shrink-0 rounded-sm text-muted-foreground"
            onClick={() => void refresh()}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <IconRefresh aria-hidden="true" className="size-4" stroke={1.5} />
          </Button>
        </IconTooltip>
      </div>

      {requestError || watchMessage ? (
        <div
          aria-live="polite"
          className="flex min-h-8 shrink-0 items-center gap-2 bg-amber-500/10 px-2.5 text-[11px] text-amber-800 dark:text-amber-200"
        >
          <IconAlertTriangle aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="truncate" title={requestError ? errorMessage(requestError) : watchMessage ?? ''}>
            {requestError ? errorMessage(requestError) : watchMessage}
          </span>
        </div>
      ) : null}

      <div className="relative min-h-0 flex-1 overflow-hidden bg-muted/30">
        {isLocationLoading || (location?.availability === 'available' && isInventoryLoading) ? (
          <ImagePlaceholder message="Loading the Image dock…" />
        ) : location?.availability === 'unavailable' ? (
          <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
            <IconAlertTriangle aria-hidden="true" className="size-8 text-amber-500" stroke={1.5} />
            <div>
              <p className="text-sm font-medium text-foreground">Selected folder unavailable</p>
              <p className="mt-1 max-w-md text-pretty text-xs leading-5 text-muted-foreground">
                Reconnect the folder on this host, choose another folder, or reset to the project root.
              </p>
            </div>
          </div>
        ) : items.length === 0 ? (
          <ImagePlaceholder message="No images in this folder." />
        ) : (
          <>
            <div
              aria-label="Image viewer. Left click for previous, right click for next, or use arrow keys."
              className="h-full cursor-default overflow-hidden outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/70"
              onClick={() => {
                if (!pointerDragged.current) previous()
                pointerDragged.current = false
              }}
              onContextMenu={(event) => {
                event.preventDefault()
                if (!pointerDragged.current) next()
                pointerDragged.current = false
              }}
              onKeyDown={handleViewerKeyDown}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              ref={viewportRef}
              role="group"
              tabIndex={0}
            >
              <div className="flex h-full touch-pan-y">
                {carouselItems.map(({ item, slot }) => {
                  const versionKey = imageVersionKey(contentLocationRevision, item)
                  return (
                    <div
                      className="flex min-w-0 flex-[0_0_100%] items-center justify-center p-4 sm:p-6"
                      key={items.length === 2 ? `${slot}:${item.image_id}` : item.image_id}
                    >
                      {!item.readable ? (
                        <ImagePlaceholder message={`${item.name} exceeds the 50 MiB viewer limit.`} />
                      ) : decodeFailures.has(versionKey) ? (
                        <ImagePlaceholder message={`${item.name} could not be decoded.`} />
                      ) : (
                        <img
                          alt={slot === 'current' ? item.name : ''}
                          className="max-h-full max-w-full select-none object-contain shadow-sm outline outline-1 -outline-offset-1 outline-black/10 dark:outline-white/10"
                          draggable={false}
                          height={1200}
                          onError={() => {
                            if (decodeRefreshesRef.current.has(versionKey)) return
                            decodeRefreshesRef.current.add(versionKey)
                            void refreshInventory().finally(() => {
                              if (!currentVersionKeysRef.current.has(versionKey)) return
                              setDecodeFailures((current) => {
                                if (current.has(versionKey)) return current
                                const nextFailures = new Set(current)
                                nextFailures.add(versionKey)
                                return nextFailures
                              })
                            })
                          }}
                          src={imageDockContentUrl(scope, item.image_id, contentLocationRevision)}
                          width={1600}
                        />
                      )}
                    </div>
                  )
                })}
              </div>
            </div>

            <IconTooltip label="Previous image">
              <Button
                aria-label="Previous image"
                className="absolute left-2 top-1/2 size-10 -translate-y-1/2 bg-background/90 shadow-md transition-transform"
                onClick={(event) => {
                  event.stopPropagation()
                  previous()
                }}
                size="icon-lg"
                type="button"
                variant="outline"
              >
                <IconChevronLeft aria-hidden="true" className="size-5" />
              </Button>
            </IconTooltip>
            <IconTooltip label="Next image">
              <Button
                aria-label="Next image"
                className="absolute right-2 top-1/2 size-10 -translate-y-1/2 bg-background/90 shadow-md transition-transform"
                onClick={(event) => {
                  event.stopPropagation()
                  next()
                }}
                size="icon-lg"
                type="button"
                variant="outline"
              >
                <IconChevronRight aria-hidden="true" className="size-5" />
              </Button>
            </IconTooltip>

            <div className="pointer-events-none absolute inset-x-2 bottom-2 flex items-end justify-between gap-2 text-[10px] text-muted-foreground">
              <span className="rounded-md bg-background/90 px-2 py-1 shadow-sm">
                Left click previous · Right click next · Drag or use arrows
              </span>
              <span className="max-w-[55%] truncate rounded-md bg-background/90 px-2 py-1 shadow-sm tabular-nums" title={activeItem?.name}>
                {activeItem?.name} · {activeIndex + 1}/{items.length}
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  )

  return (
    <DockWorkspace
      headerClassName="bg-black"
      headerNavigation={headerNavigation}
      main={main}
      path={visiblePath}
      scrollSidebar={false}
      showSidebarLabel={false}
      sidebar={isImageListOpen ? sidebar : undefined}
      sidebarClassName="bg-muted/20"
      sidebarDefaultSize="28%"
      sidebarMinSize="24%"
      title="Image Viewer"
    />
  )
}
