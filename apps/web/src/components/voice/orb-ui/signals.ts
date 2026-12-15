import type { PdoOrbSignal, PdoOrbState } from './types'

export function clampOrbVolume(value: number | undefined) {
  if (!Number.isFinite(value)) return 0
  return Math.min(1, Math.max(0, value ?? 0))
}

export function derivePdoOrbVolume(
  state: PdoOrbState,
  signal: PdoOrbSignal,
  explicitVolume?: number,
) {
  if (explicitVolume !== undefined) return clampOrbVolume(explicitVolume)
  if (state === 'listening') {
    return clampOrbVolume(signal.inputVolume ?? signal.volume)
  }
  if (state === 'speaking') {
    return clampOrbVolume(signal.outputVolume ?? signal.volume)
  }
  return clampOrbVolume(signal.volume)
}
