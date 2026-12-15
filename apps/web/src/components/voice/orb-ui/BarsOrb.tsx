import type { CSSProperties } from 'react'

import { cn } from '@/lib/cn'

import type { PassiveOrbThemeProps } from './types'

const WEIGHTS = [0.48, 0.76, 1, 0.76, 0.48] as const

function stateActivity(state: PassiveOrbThemeProps['state'], volume: number) {
  if (state === 'listening' || state === 'speaking') return 0.28 + volume * 0.72
  if (state === 'connecting' || state === 'thinking') return 0.46
  return 0.14
}

export function BarsOrb({ animationEnabled, className, size, state, volume }: PassiveOrbThemeProps) {
  const activity = stateActivity(state, volume)
  const color = state === 'error' ? 'bg-destructive' : 'bg-foreground/80'

  return (
    <span
      aria-hidden="true"
      className={cn('flex items-center justify-center', className)}
      data-orb-renderer="bars"
      style={{ height: size, width: size }}
    >
      <span className="flex items-center justify-center" style={{ gap: Math.max(3, size * 0.035) }}>
        {WEIGHTS.map((weight, index) => {
          const phaseOffset = animationEnabled && (state === 'connecting' || state === 'thinking')
            ? (index % 2 === 0 ? 0.78 : 1.14)
            : 1
          const scale = Math.max(0.12, activity * weight * phaseOffset)
          const style: CSSProperties = {
            borderRadius: Math.max(2, size * 0.03),
            height: size * 0.55,
            transform: `scaleY(${scale})`,
            transitionDuration: animationEnabled ? '140ms' : '0ms',
            width: Math.max(3, size * 0.055),
          }
          return (
            <span
              className={cn(
                color,
                'origin-center transition-[transform,background-color] ease-out',
              )}
              key={index}
              style={style}
            />
          )
        })}
      </span>
    </span>
  )
}
