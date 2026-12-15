import { type FormEvent, useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Switch } from '@/components/ui/switch'
import type {
  VoiceProfileBehaviorV1,
  VoiceProfileResponse,
} from '@/lib/organization-voice-api'

export const DEFAULT_VOICE_BEHAVIOR: Required<VoiceProfileBehaviorV1> = {
  speech_language: 'en',
  greeting_mode: 'none',
  greeting_text: null,
  interruption_enabled: true,
  vad_threshold: 0.7,
  vad_start_secs: 0.2,
  vad_stop_secs: 0.8,
  turn_strategy: 'smart_turn_v3',
  turn_stop_secs: 1.2,
  max_utterance_secs: 60,
  echo_cancellation: true,
  noise_suppression: true,
  auto_gain_control: true,
  playback_gain: 1,
  show_interim_transcript: true,
  orb_theme: 'bars',
}

export type VoiceProfileEditorValue = {
  behavior: VoiceProfileBehaviorV1
  enabled: boolean
  name: string
}

function behaviorFor(profile?: VoiceProfileResponse | null): Required<VoiceProfileBehaviorV1> {
  return { ...DEFAULT_VOICE_BEHAVIOR, ...(profile?.behavior ?? {}) }
}

function NumberField({
  id,
  label,
  max,
  min,
  onChange,
  step,
  value,
}: {
  id: string
  label: string
  max: number
  min: number
  onChange: (value: number) => void
  step: number
  value: number
}) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        max={max}
        min={min}
        onChange={(event) => onChange(event.currentTarget.valueAsNumber)}
        step={step}
        type="number"
        value={value}
      />
    </div>
  )
}

function ToggleField({
  checked,
  description,
  id,
  label,
  onCheckedChange,
}: {
  checked: boolean
  description: string
  id: string
  label: string
  onCheckedChange: (checked: boolean) => void
}) {
  return (
    <div className="flex min-h-12 items-center justify-between gap-4 rounded-lg border border-border/70 px-3 py-2.5">
      <div className="min-w-0">
        <Label htmlFor={id}>{label}</Label>
        <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{description}</p>
      </div>
      <Switch checked={checked} id={id} onCheckedChange={onCheckedChange} />
    </div>
  )
}

export function VoiceProfileEditor({
  busy,
  onCancel,
  onSubmit,
  profile,
}: {
  busy: boolean
  onCancel?: () => void
  onSubmit: (value: VoiceProfileEditorValue) => void
  profile?: VoiceProfileResponse | null
}) {
  const [name, setName] = useState(profile?.name ?? '')
  const [enabled, setEnabled] = useState(profile?.enabled ?? true)
  const [behavior, setBehavior] = useState<Required<VoiceProfileBehaviorV1>>(
    behaviorFor(profile),
  )

  useEffect(() => {
    setName(profile?.name ?? '')
    setEnabled(profile?.enabled ?? true)
    setBehavior(behaviorFor(profile))
  }, [profile])

  const updateBehavior = <Key extends keyof Required<VoiceProfileBehaviorV1>>(
    key: Key,
    value: Required<VoiceProfileBehaviorV1>[Key],
  ) => setBehavior((current) => ({ ...current, [key]: value }))

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const normalizedName = name.trim()
    if (!normalizedName) return
    const normalizedBehavior: VoiceProfileBehaviorV1 = {
      ...behavior,
      greeting_text: behavior.greeting_mode === 'literal'
        ? behavior.greeting_text?.trim() || null
        : null,
    }
    onSubmit({ behavior: normalizedBehavior, enabled, name: normalizedName })
  }

  return (
    <form className="grid gap-5" onSubmit={submit}>
      <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
        <div className="grid gap-1.5">
          <Label htmlFor="voice-profile-name">Profile name</Label>
          <Input
            autoComplete="off"
            id="voice-profile-name"
            maxLength={120}
            onChange={(event) => setName(event.currentTarget.value)}
            placeholder="Primary voice"
            value={name}
          />
        </div>
        <ToggleField
          checked={enabled}
          description="Disabled profiles cannot start new sessions."
          id="voice-profile-enabled"
          label="Enabled"
          onCheckedChange={setEnabled}
        />
      </div>

      <fieldset className="grid gap-4 rounded-xl border border-border/70 p-4">
        <legend className="px-1 text-sm font-semibold">Conversation behavior</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor="voice-greeting-mode">Greeting</Label>
            <NativeSelect
              id="voice-greeting-mode"
              onChange={(event) => {
                const mode = event.currentTarget.value === 'literal' ? 'literal' : 'none'
                setBehavior((current) => ({
                  ...current,
                  greeting_mode: mode,
                  greeting_text: mode === 'literal' ? current.greeting_text ?? '' : null,
                }))
              }}
              value={behavior.greeting_mode}
            >
              <NativeSelectOption value="none">No automatic greeting</NativeSelectOption>
              <NativeSelectOption value="literal">Literal greeting</NativeSelectOption>
            </NativeSelect>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="voice-turn-strategy">Turn strategy</Label>
            <NativeSelect
              id="voice-turn-strategy"
              onChange={(event) => updateBehavior(
                'turn_strategy',
                event.currentTarget.value === 'vad_only' ? 'vad_only' : 'smart_turn_v3',
              )}
              value={behavior.turn_strategy}
            >
              <NativeSelectOption value="smart_turn_v3">SmartTurn v3 + Silero</NativeSelectOption>
              <NativeSelectOption value="vad_only">VAD only</NativeSelectOption>
            </NativeSelect>
          </div>
        </div>
        {behavior.greeting_mode === 'literal' ? (
          <div className="grid gap-1.5">
            <Label htmlFor="voice-greeting-text">Greeting text</Label>
            <Input
              id="voice-greeting-text"
              maxLength={500}
              onChange={(event) => updateBehavior('greeting_text', event.currentTarget.value)}
              placeholder="Hello. How can I help?"
              required
              value={behavior.greeting_text ?? ''}
            />
          </div>
        ) : null}
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <NumberField
            id="voice-vad-threshold"
            label="VAD threshold"
            max={0.95}
            min={0.1}
            onChange={(value) => updateBehavior('vad_threshold', value)}
            step={0.05}
            value={behavior.vad_threshold}
          />
          <NumberField
            id="voice-vad-start"
            label="Speech start (s)"
            max={2}
            min={0.05}
            onChange={(value) => updateBehavior('vad_start_secs', value)}
            step={0.05}
            value={behavior.vad_start_secs}
          />
          <NumberField
            id="voice-vad-stop"
            label="Speech stop (s)"
            max={5}
            min={0.1}
            onChange={(value) => updateBehavior('vad_stop_secs', value)}
            step={0.1}
            value={behavior.vad_stop_secs}
          />
          <NumberField
            id="voice-turn-stop"
            label="Turn stop (s)"
            max={8}
            min={0.2}
            onChange={(value) => updateBehavior('turn_stop_secs', value)}
            step={0.1}
            value={behavior.turn_stop_secs}
          />
        </div>
      </fieldset>

      <fieldset className="grid gap-4 rounded-xl border border-border/70 p-4">
        <legend className="px-1 text-sm font-semibold">Playback and device policy</legend>
        <div className="grid gap-3 sm:grid-cols-2">
          <ToggleField
            checked={behavior.interruption_enabled}
            description="Allow user speech to cancel active synthesis."
            id="voice-interruption"
            label="Interruption"
            onCheckedChange={(checked) => updateBehavior('interruption_enabled', checked)}
          />
          <ToggleField
            checked={behavior.show_interim_transcript}
            description="Show bounded interim captions while speech is recognized."
            id="voice-interim-captions"
            label="Interim captions"
            onCheckedChange={(checked) => updateBehavior('show_interim_transcript', checked)}
          />
          <ToggleField
            checked={behavior.echo_cancellation}
            description="Request browser acoustic echo cancellation."
            id="voice-echo-cancellation"
            label="Echo cancellation"
            onCheckedChange={(checked) => updateBehavior('echo_cancellation', checked)}
          />
          <ToggleField
            checked={behavior.noise_suppression}
            description="Request browser noise suppression."
            id="voice-noise-suppression"
            label="Noise suppression"
            onCheckedChange={(checked) => updateBehavior('noise_suppression', checked)}
          />
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberField
            id="voice-playback-gain"
            label="Playback gain"
            max={1}
            min={0}
            onChange={(value) => updateBehavior('playback_gain', value)}
            step={0.05}
            value={behavior.playback_gain}
          />
          <NumberField
            id="voice-max-utterance"
            label="Maximum utterance (s)"
            max={180}
            min={5}
            onChange={(value) => updateBehavior('max_utterance_secs', value)}
            step={1}
            value={behavior.max_utterance_secs}
          />
          <div className="grid gap-1.5">
            <Label htmlFor="voice-orb-theme">Orb appearance</Label>
            <NativeSelect
              id="voice-orb-theme"
              onChange={(event) => {
                const value = event.currentTarget.value
                updateBehavior(
                  'orb_theme',
                  value === 'circle' || value === 'cloud' ? value : 'bars',
                )
              }}
              value={behavior.orb_theme}
            >
              <NativeSelectOption value="bars">Bars</NativeSelectOption>
              <NativeSelectOption value="circle">Circle</NativeSelectOption>
              <NativeSelectOption value="cloud">Cloud</NativeSelectOption>
            </NativeSelect>
            <p className="text-xs leading-5 text-muted-foreground">
              Appearance persists with this profile and never switches automatically.
            </p>
          </div>
        </div>
      </fieldset>

      <div className="flex flex-wrap justify-end gap-2">
        {onCancel ? (
          <Button disabled={busy} onClick={onCancel} type="button" variant="ghost">
            Cancel
          </Button>
        ) : null}
        <Button disabled={busy || !name.trim()} type="submit">
          {busy ? 'Saving…' : profile ? 'Save profile' : 'Create profile'}
        </Button>
      </div>
    </form>
  )
}
