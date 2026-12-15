import { type ComponentType } from 'react'

import { cn } from '@/lib/cn'

/**
 * Workbench / rail icons — Phosphor only (no Material Symbols / Tabler).
 *
 * Contract:
 * - Box: 18×18 (width/height attrs + size-[18px])
 * - Geometry: Phosphor Bold (viewBox 0 0 256 256)
 * - Color: currentColor (inherits muted/foreground chrome tokens)
 */
export const RAIL_SPEC_ICON_SIZE = 18
/** Kept for callers that pass stroke; fill icons ignore stroke. */
export const RAIL_SPEC_ICON_STROKE = 0

type RailSpecIconProps = {
  className?: string
  size?: number | string
  /** Ignored — fill icons do not use stroke width. */
  stroke?: number
}

function PhosphorBoldIcon({
  className,
  path,
}: {
  className?: string
  path: string
}) {
  return (
    <svg
      aria-hidden="true"
      className={cn('ic shrink-0 size-[18px]', className)}
      fill="currentColor"
      focusable="false"
      height={RAIL_SPEC_ICON_SIZE}
      viewBox="0 0 256 256"
      width={RAIL_SPEC_ICON_SIZE}
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d={path} />
    </svg>
  )
}

function createPhosphorBoldIcon(path: string): ComponentType<RailSpecIconProps> {
  return function RailPhosphorIcon({ className }: RailSpecIconProps) {
    return <PhosphorBoldIcon className={className} path={path} />
  }
}

/** Phosphor Bold Archive. */
export const RailArchiveIcon = createPhosphorBoldIcon(
  'M208,32H176V24a12,12,0,0,0-24,0v8H104V24a12,12,0,0,0-24,0v8H48A20,20,0,0,0,28,52V208a20,20,0,0,0,20,20H208a20,20,0,0,0,20-20V52A20,20,0,0,0,208,32ZM52,56H80v4a12,12,0,0,0,24,0V56h48v4a12,12,0,0,0,24,0V56h28V84H52ZM208,204H48V108H208Z',
)

/** Phosphor Bold ArrowLeft. */
export const RailBackIcon = createPhosphorBoldIcon(
  'M228,128a12,12,0,0,1-12,12H69l51.52,51.51a12,12,0,0,1-17,17l-72-72a12,12,0,0,1,0-17l72-72a12,12,0,0,1,17,17L69,116H216A12,12,0,0,1,228,128Z',
)

/** Phosphor Bold Book. */
export const RailBooksIcon = createPhosphorBoldIcon(
  'M208,20H72A36,36,0,0,0,36,56V224a12,12,0,0,0,12,12H192a12,12,0,0,0,0-24H60a12,12,0,0,1,0-24H208a12,12,0,0,0,12-12V32A12,12,0,0,0,208,20Zm-12,140H72a35.59,35.59,0,0,0-12,2.06V56A12,12,0,0,1,72,44H196Z',
)

/** Phosphor Bold UsersThree — agents. */
export function RailAgentsIcon({ className }: RailSpecIconProps) {
  return (
    <PhosphorBoldIcon
      className={className}
      path="M100,124a12,12,0,1,1,12-12A12,12,0,0,1,100,124Zm56-24a12,12,0,1,0,12,12A12,12,0,0,0,156,100Zm-4.27,45.23a45,45,0,0,1-47.46,0,8,8,0,0,0-8.54,13.54,61,61,0,0,0,64.54,0,8,8,0,0,0-8.54-13.54ZM216,80v96a32.06,32.06,0,0,1-24,31v17a16,16,0,0,1-16,16H80a16,16,0,0,1-16-16V207a32.06,32.06,0,0,1-24-31V80A32,32,0,0,1,72,48H88V32a16,16,0,0,1,16-16h48a16,16,0,0,1,16,16V48h16A32,32,0,0,1,216,80ZM104,48h48V32H104Zm72,176V208H80v16ZM200,80a16,16,0,0,0-16-16H72A16,16,0,0,0,56,80v96a16,16,0,0,0,16,16H184a16,16,0,0,0,16-16Z"
    />
  )
}

/** Phosphor Bold Briefcase — customizations. */
export function RailCustomizationsIcon({ className }: RailSpecIconProps) {
  return (
    <PhosphorBoldIcon
      className={className}
      path="M224,60H180V48a28,28,0,0,0-28-28H104A28,28,0,0,0,76,48V60H32A20,20,0,0,0,12,80V192a20,20,0,0,0,20,20H224a20,20,0,0,0,20-20V80A20,20,0,0,0,224,60ZM100,48a4,4,0,0,1,4-4h48a4,4,0,0,1,4,4V60H100ZM220,188H36V128H68v4a12,12,0,0,0,24,0v-4h72v4a12,12,0,0,0,24,0v-4h32Zm0-84H188v-4a12,12,0,0,0-24,0v4H92v-4a12,12,0,0,0-24,0v4H36V84H220Z"
    />
  )
}

/** Phosphor Bold House — home. */
export function RailHomeIcon({ className }: RailSpecIconProps) {
  return (
    <PhosphorBoldIcon
      className={className}
      path="M224.49,108.2l-80-80a20,20,0,0,0-28.28,0l-80,80A19.86,19.86,0,0,0,32,122.34V216a20,20,0,0,0,20,20h48a20,20,0,0,0,20-20V164h16v52a20,20,0,0,0,20,20h48a20,20,0,0,0,20-20V122.34A19.86,19.86,0,0,0,224.49,108.2ZM200,208H160V156a20,20,0,0,0-20-20H116a20,20,0,0,0-20,20v52H56V126.34l72-72,72,72Z"
    />
  )
}

/** Phosphor Bold Folder — projects. */
export const RailProjectsIcon = createPhosphorBoldIcon(
  'M216,68H132L105.6,48.2A20.1,20.1,0,0,0,93.6,44H40A20,20,0,0,0,20,64V200a20,20,0,0,0,20,20H216a20,20,0,0,0,20-20V88A20,20,0,0,0,216,68Zm-4,128H44V68H92l26.4,19.8A20.1,20.1,0,0,0,130.4,92H212Z',
)

/** Phosphor Bold Sidebar. */
export const RailLayoutCollapseIcon = createPhosphorBoldIcon(
  'M216,36H40A20,20,0,0,0,20,56V200a20,20,0,0,0,20,20H216a20,20,0,0,0,20-20V56A20,20,0,0,0,216,36Zm-4,160H92V60H212Z',
)

/** Phosphor Bold Sidebar (expanded panel side). */
export const RailLayoutExpandIcon = createPhosphorBoldIcon(
  'M216,36H40A20,20,0,0,0,20,56V200a20,20,0,0,0,20,20H216a20,20,0,0,0,20-20V56A20,20,0,0,0,216,36ZM44,60H164V196H44Z',
)

/** Phosphor Bold ListBullets. */
export const RailLibraryIcon = createPhosphorBoldIcon(
  'M84,64a12,12,0,0,1,12-12H216a12,12,0,0,1,0,24H96A12,12,0,0,1,84,64Zm132,52H96a12,12,0,0,0,0,24H216a12,12,0,0,0,0-24Zm0,64H96a12,12,0,0,0,0,24H216a12,12,0,0,0,0-24ZM44,52A16,16,0,1,0,60,68,16,16,0,0,0,44,52Zm0,64a16,16,0,1,0,16,16A16,16,0,0,0,44,116Zm0,64a16,16,0,1,0,16,16A16,16,0,0,0,44,180Z',
)

/** Phosphor Bold ChatCircle. */
export const RailMessageIcon = createPhosphorBoldIcon(
  'M128,20A108,108,0,0,0,31.85,177.23L20.33,211.76a20,20,0,0,0,24.91,24.91l34.53-11.52A108,108,0,1,0,128,20Zm0,192a84,84,0,0,1-42.06-11.34,12,12,0,0,0-9.74-1l-32.05,10.68,10.68-32.05a12,12,0,0,0-1-9.74A84,84,0,1,1,128,212Z',
)

/** Phosphor Bold ChatCirclePlus. */
export const RailMessageAddIcon = createPhosphorBoldIcon(
  'M128,20A108,108,0,0,0,31.85,177.23L20.33,211.76a20,20,0,0,0,24.91,24.91l34.53-11.52A108,108,0,1,0,128,20Zm0,192a84,84,0,0,1-42.06-11.34,12,12,0,0,0-9.74-1l-32.05,10.68,10.68-32.05a12,12,0,0,0-1-9.74A84,84,0,1,1,128,212Zm40-100H140V92a12,12,0,0,0-24,0v20H96a12,12,0,0,0,0,24h20v20a12,12,0,0,0,24,0V136h28a12,12,0,0,0,0-24Z',
)

export const RailMessagesIcon = RailMessageIcon

/** Phosphor Bold PuzzlePiece. */
export const RailPlugIcon = createPhosphorBoldIcon(
  'M221.66,162.34a12,12,0,0,0-11.55-.69,36,36,0,0,1-35.22-1.29,12,12,0,0,0-15.15,2l-17.1,21.38a12,12,0,0,0,2,16.87,36,36,0,0,1,11.55,38.5,12,12,0,0,0,11.21,15.89h.32A108.25,108.25,0,0,0,256,162.66a12,12,0,0,0-11.6-12.32A36.13,36.13,0,0,1,221.66,162.34ZM34.34,93.66a12,12,0,0,0,11.55.69,36,36,0,0,1,35.22,1.29,12,12,0,0,0,15.15-2l17.1-21.38a12,12,0,0,0-2-16.87A36,36,0,0,1,100.15,16.9,12,12,0,0,0,88.94,1h-.32A108.25,108.25,0,0,0,0,93.34,12,12,0,0,0,11.6,105.66,36.13,36.13,0,0,1,34.34,93.66Z',
)

/** Phosphor Bold PencilSimple. */
export const RailPlusIcon = createPhosphorBoldIcon(
  'M230.14,70.54,185.46,25.86a20,20,0,0,0-28.28,0L30.86,152.18A19.85,19.85,0,0,0,25,166.34V208a20,20,0,0,0,20,20H86.66a19.85,19.85,0,0,0,14.16-5.86L230.14,98.82a20,20,0,0,0,0-28.28ZM91.31,204H48V160.69l88-88L179.31,116ZM192,103.31,148.69,60l20-20L212,83.31Z',
)

/** Phosphor Bold Brain. */
export const RailRobotIcon = createPhosphorBoldIcon(
  'M248,124a56.14,56.14,0,0,0-32-50.65V72a52,52,0,0,0-52-52H92A52,52,0,0,0,40,72v1.35a56,56,0,0,0,0,101.3V176a52,52,0,0,0,52,52h72a52,52,0,0,0,52-52v-1.35A56.14,56.14,0,0,0,248,124ZM88,44h80a28,28,0,0,1,28,28v8.07A56.4,56.4,0,0,0,172,72H84a56.4,56.4,0,0,0-24,8.07V72A28,28,0,0,1,88,44ZM52,124a32,32,0,1,1,32,32A32,32,0,0,1,52,124Zm112,72H92a28,28,0,0,1-28-28v-8.07A56.4,56.4,0,0,0,84,184h88a56.4,56.4,0,0,0,24-8.07V168a28,28,0,0,1-28,28Zm24-40a32,32,0,1,1,32-32A32,32,0,0,1,188,156Z',
)

/** Phosphor Bold Faders — settings (16px chrome). */
export function RailSettingsIcon({ className }: RailSpecIconProps) {
  return (
    <PhosphorBoldIcon
      className={className}
      path="M176,80a12,12,0,0,1,12-12h28a12,12,0,0,1,0,24H188A12,12,0,0,1,176,80ZM40,92h96v12a12,12,0,0,0,24,0V56a12,12,0,0,0-24,0V68H40a12,12,0,0,0,0,24Zm176,72H124a12,12,0,0,0,0,24h92a12,12,0,0,0,0-24ZM84,140a12,12,0,0,0-12,12v12H40a12,12,0,0,0,0,24H72v12a12,12,0,0,0,24,0V152A12,12,0,0,0,84,140Z"
    />
  )
}

/** Phosphor Bold DotsThree. */
export const RailAccountChevronIcon = createPhosphorBoldIcon(
  'M140,128a12,12,0,1,1-12-12A12,12,0,0,1,140,128Zm56-12a12,12,0,1,0,12,12A12,12,0,0,0,196,116ZM60,116a12,12,0,1,0,12,12A12,12,0,0,0,60,116Z',
)

/** Phosphor Bold SignOut. */
export const RailMenuLogoutIcon = createPhosphorBoldIcon(
  'M120,220a12,12,0,0,1-12,12H48a20,20,0,0,1-20-20V44A20,20,0,0,1,48,24h60a12,12,0,0,1,0,24H52V208h56A12,12,0,0,1,120,220Zm113.66-97.66-40-40a12,12,0,0,0-17,17L196.69,116H112a12,12,0,0,0,0,24h84.69l-20,20a12,12,0,0,0,17,17l40-40A12,12,0,0,0,233.66,122.34Z',
)
