import { useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'

import './group-threads-nav.css'

const arrowStep = 12

export function GroupThreadsDivider({
  width,
  min,
  max,
  onChange,
}: {
  width: number
  min: number
  max: number
  onChange: (width: number) => void
}) {
  const drag = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null)
  const [dragging, setDragging] = useState(false)
  const lower = Math.min(min, max)
  const upper = Math.max(min, max)
  const clamp = (value: number) => Math.min(upper, Math.max(lower, Math.round(value)))
  const current = clamp(width)
  const apply = (value: number) => {
    const next = clamp(value)
    if (next !== current) onChange(next)
  }

  const finishDrag = (event: PointerEvent<HTMLDivElement>) => {
    const active = drag.current
    if (!active || active.pointerId !== event.pointerId) return
    drag.current = null
    setDragging(false)
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }

  return (
    <div
      aria-label="Resize Threads"
      aria-orientation="vertical"
      aria-valuemax={Math.round(upper)}
      aria-valuemin={Math.round(lower)}
      aria-valuenow={Math.round(current)}
      aria-valuetext={`${Math.round(current)} pixels`}
      className="pdo-pane-divider pdo-threads-divider"
      data-dragging={dragging ? 'true' : undefined}
      role="separator"
      tabIndex={0}
      onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
        let next: number | null = null
        switch (event.key) {
          case 'ArrowLeft': next = current - arrowStep; break
          case 'ArrowRight': next = current + arrowStep; break
          case 'Home': next = lower; break
          case 'End': next = upper; break
          default: return
        }
        event.preventDefault()
        event.stopPropagation()
        apply(next)
      }}
      onLostPointerCapture={() => {
        drag.current = null
        setDragging(false)
      }}
      onPointerCancel={finishDrag}
      onPointerDown={(event: PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0) return
        event.preventDefault()
        event.currentTarget.focus({ preventScroll: true })
        event.currentTarget.setPointerCapture(event.pointerId)
        drag.current = { pointerId: event.pointerId, startX: event.clientX, startWidth: current }
        setDragging(true)
      }}
      onPointerMove={(event: PointerEvent<HTMLDivElement>) => {
        const active = drag.current
        if (!active || active.pointerId !== event.pointerId) return
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
        apply(active.startWidth + event.clientX - active.startX)
      }}
      onPointerUp={finishDrag}
    >
      <span aria-hidden="true" className="pdo-pane-divider-hit" />
    </div>
  )
}
