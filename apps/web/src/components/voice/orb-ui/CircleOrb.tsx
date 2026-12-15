import { cn } from '@/lib/cn'

import type { PassiveOrbThemeProps } from './types'

export function CircleOrb({ animationEnabled, className, size, state, volume }: PassiveOrbThemeProps) {
  const diameter = size * 0.52
  const active = state !== 'idle' && state !== 'error'
  const scale = state === 'listening'
    ? 0.84 + volume * 0.16
    : state === 'speaking'
      ? 0.96 + volume * 0.1
      : active
        ? 0.96
        : 0.86

  return (
    <span
      aria-hidden="true"
      className={cn('grid place-items-center', className)}
      data-orb-renderer="circle"
      style={{ height: size, width: size }}
    >
      <span className="relative block rounded-full" style={{ height: diameter, width: diameter }}>
        <span
          className={cn(
            'absolute inset-0 rounded-full blur-md transition-[opacity,transform] ease-out',
            state === 'error' ? 'bg-destructive/30' : 'bg-foreground/15',
          )}
          style={{
            opacity: active ? 0.9 : 0.35,
            transform: `scale(${scale * 1.16})`,
            transitionDuration: animationEnabled ? '180ms' : '0ms',
          }}
        />
        <span
          className={cn(
            'relative block h-full w-full rounded-full transition-[background-color,opacity,transform] ease-out',
            state === 'error' ? 'bg-destructive' : 'bg-foreground/80',
          )}
          style={{
            opacity: active || state === 'error' ? 1 : 0.46,
            transform: `scale(${scale})`,
            transitionDuration: animationEnabled ? '160ms' : '0ms',
          }}
        />
      </span>
    </span>
  )
}
