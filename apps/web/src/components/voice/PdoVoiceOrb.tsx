import { cn } from '@/lib/cn'

import {
  BarsOrb,
  CircleOrb,
  CloudOrb,
  derivePdoOrbVolume,
  useOrbAnimationEnabled,
  type PdoOrbAppearance,
  type PdoOrbSignal,
  type PdoOrbState,
} from './orb-ui'

export type PdoVoiceOrbProps = {
  appearance?: PdoOrbAppearance
  className?: string
  label?: string
  signal?: PdoOrbSignal
  size?: number
  state?: PdoOrbState
  volume?: number
}

/**
 * Custody-backed, controlled visual only. It owns no input device, provider,
 * transport, storage, network request, or Start/Stop interaction.
 */
export function PdoVoiceOrb({
  appearance = 'bars',
  className,
  label = 'Voice activity',
  signal,
  size = 96,
  state: stateProp,
  volume: volumeProp,
}: PdoVoiceOrbProps) {
  const animationEnabled = useOrbAnimationEnabled()
  const state = stateProp ?? signal?.state ?? 'idle'
  const normalizedSignal = signal ?? { state }
  const volume = derivePdoOrbVolume(state, normalizedSignal, volumeProp)
  const props = { animationEnabled, className, size, state, volume }

  return (
    <span
      aria-label={label}
      className={cn('inline-grid shrink-0 place-items-center', className)}
      data-orb-animation={animationEnabled ? 'running' : 'paused'}
      data-orb-appearance={appearance}
      data-orb-state={state}
      role="img"
    >
      {appearance === 'circle' ? (
        <CircleOrb {...props} />
      ) : appearance === 'cloud' ? (
        <CloudOrb {...props} />
      ) : (
        <BarsOrb {...props} />
      )}
    </span>
  )
}
