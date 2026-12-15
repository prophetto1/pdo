export type PdoOrbState =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'error'

export type PdoOrbAppearance = 'bars' | 'circle' | 'cloud'

export type PdoOrbSignal = {
  state: PdoOrbState
  volume?: number
  inputVolume?: number
  outputVolume?: number
}

export type PassiveOrbThemeProps = {
  animationEnabled: boolean
  className?: string
  size: number
  state: PdoOrbState
  volume: number
}
