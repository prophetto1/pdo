'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { PipecatClient, type TransportState } from '@pipecat-ai/client-js'
import { SmallWebRTCTransport } from '@pipecat-ai/small-webrtc-transport'
import { IconPlayerPlay, IconPlayerStop } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { RotateCw } from 'lucide-react'

import { PdoVoiceOrb } from '@/components/voice/PdoVoiceOrb'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useVoiceProfiles } from '@/hooks/use-organization-voice'
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { cn } from '@/lib/cn'
import { errorMessage } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import {
  createVoiceSession,
  reconnectVoiceSession,
  stopVoiceSession,
  voiceOfferRequest,
  type VoiceSessionCreated,
  type VoiceSessionScope,
} from '@/lib/organization-voice-api'
import {
  getRoomInvocationOptions,
  roomInvocationOptionsQueryKey,
} from '@/lib/room-agents-api'

type VoicePhase =
  | 'off'
  | 'connecting'
  | 'reconnecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'error'
type Caption = { speaker: 'you' | 'agent'; text: string }
type DeviceState = 'unknown' | 'ready' | 'permission-denied' | 'unavailable'

function voiceStatusLabel(phase: VoicePhase) {
  if (phase === 'off') return 'Ready'
  if (phase === 'connecting') return 'Connecting'
  if (phase === 'reconnecting') return 'Reconnecting'
  if (phase === 'listening') return 'Listening'
  if (phase === 'thinking') return 'Thinking'
  if (phase === 'speaking') return 'Speaking'
  return 'Needs attention'
}

function deviceFailure(error: unknown): { message: string; state: DeviceState } {
  if (error instanceof DOMException && error.name === 'NotAllowedError') {
    return {
      message: 'Microphone permission was denied. Allow access in the browser, then start again.',
      state: 'permission-denied',
    }
  }
  if (error instanceof DOMException && error.name === 'NotFoundError') {
    return {
      message: 'No available microphone was found.',
      state: 'unavailable',
    }
  }
  return { message: errorMessage(error), state: 'unavailable' }
}

async function preflightMicrophone(
  audioDeviceId: string | undefined,
  behavior: {
    auto_gain_control?: boolean
    echo_cancellation?: boolean
    noise_suppression?: boolean
  },
) {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new DOMException('No browser microphone API is available.', 'NotFoundError')
  }
  const audio: MediaTrackConstraints = {
    autoGainControl: behavior.auto_gain_control ?? true,
    echoCancellation: behavior.echo_cancellation ?? true,
    noiseSuppression: behavior.noise_suppression ?? true,
  }
  if (audioDeviceId) audio.deviceId = { exact: audioDeviceId }
  const stream = await navigator.mediaDevices.getUserMedia({ audio, video: false })
  for (const track of stream.getTracks()) track.stop()
}

export function LiveVoiceController({
  audioDeviceId,
  className,
  lastAcknowledgedRoomCursor = 'room-initial',
  organizationPublicId,
  projectPublicId,
  sessionHash,
}: {
  audioDeviceId?: string
  className?: string
  lastAcknowledgedRoomCursor?: string
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}) {
  const scope: VoiceSessionScope = useMemo(() => ({
    organizationPublicId,
    projectPublicId,
    sessionHash,
  }), [organizationPublicId, projectPublicId, sessionHash])
  const [phase, setPhase] = useState<VoicePhase>('off')
  const [caption, setCaption] = useState<Caption | null>(null)
  const [localLevel, setLocalLevel] = useState(0)
  const [remoteLevel, setRemoteLevel] = useState(0)
  const [selectedRuntimeId, setSelectedRuntimeId] = useState('')
  const [failure, setFailure] = useState<string | null>(null)
  const [deviceState, setDeviceState] = useState<DeviceState>('unknown')
  const [interrupted, setInterrupted] = useState(false)
  const clientRef = useRef<PipecatClient | null>(null)
  const voiceSessionRef = useRef<VoiceSessionCreated | null>(null)
  const phaseRef = useRef<VoicePhase>('off')
  const stoppingRef = useRef(false)
  const reconnectingRef = useRef(false)
  const reconnectAttemptedRef = useRef(false)
  const roomCursorRef = useRef(lastAcknowledgedRoomCursor)

  useEffect(() => {
    phaseRef.current = phase
  }, [phase])
  useEffect(() => {
    roomCursorRef.current = lastAcknowledgedRoomCursor.trim().slice(0, 160) || 'room-initial'
  }, [lastAcknowledgedRoomCursor])

  const runtimeQuery = useQuery({
    queryKey: roomInvocationOptionsQueryKey(scope),
    queryFn: () => getRoomInvocationOptions(scope),
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: false,
  })
  const definitionsQuery = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.list(organizationPublicId, projectPublicId),
    queryFn: () => listAgentDefinitions(organizationPublicId, projectPublicId),
    staleTime: 60_000,
  })
  const profilesQuery = useVoiceProfiles(organizationPublicId)
  const eligibleRuntimes = useMemo(
    () => (runtimeQuery.data?.runtime_sessions ?? []).filter(
      (runtime) => runtime.harness_profile_id === 'provider-chat' && runtime.status === 'online',
    ),
    [runtimeQuery.data?.runtime_sessions],
  )
  const selectedRuntime = eligibleRuntimes.find(
    (runtime) => runtime.runtime_session_id === selectedRuntimeId,
  ) ?? eligibleRuntimes[0] ?? null
  const selectedDefinition = definitionsQuery.data?.items.find(
    (definition) => definition.public_id === selectedRuntime?.actor_id,
  ) ?? null
  const voiceProfiles = profilesQuery.data?.items ?? []
  const selectedProfile = selectedDefinition?.voice_profile_public_id
    ? voiceProfiles.find(
      (profile) => profile.public_id === selectedDefinition.voice_profile_public_id,
    ) ?? null
    : voiceProfiles.find((profile) => profile.default) ?? null

  useEffect(() => {
    if (eligibleRuntimes.some((runtime) => runtime.runtime_session_id === selectedRuntimeId)) return
    setSelectedRuntimeId(eligibleRuntimes[0]?.runtime_session_id ?? '')
  }, [eligibleRuntimes, selectedRuntimeId])

  const setTransportPhase = (state: TransportState) => {
    if (state === 'ready' || state === 'connected') setPhase('listening')
    else if (state === 'error') setPhase('error')
    else if (state !== 'disconnected' && state !== 'disconnecting') setPhase('connecting')
  }

  const clearLevels = () => {
    setLocalLevel(0)
    setRemoteLevel(0)
  }

  async function connectTransport(session: VoiceSessionCreated) {
    const transport = new SmallWebRTCTransport()
    const client = new PipecatClient({
      transport,
      enableMic: true,
      enableCam: false,
      callbacks: {
        onTransportStateChanged: setTransportPhase,
        onLocalAudioLevel: setLocalLevel,
        onRemoteAudioLevel: setRemoteLevel,
        onUserStartedSpeaking: () => {
          if (phaseRef.current === 'speaking') setInterrupted(true)
          setPhase('listening')
        },
        onUserStoppedSpeaking: () => setPhase('thinking'),
        onBotLlmStarted: () => setPhase('thinking'),
        onBotStartedSpeaking: () => setPhase('speaking'),
        onBotStoppedSpeaking: () => setPhase('listening'),
        onUserTranscript: (data) => {
          setCaption({ speaker: 'you', text: data.text })
        },
        onBotLlmText: (data) => {
          setCaption((current) => ({
            speaker: 'agent',
            text: current?.speaker === 'agent' ? `${current.text}${data.text}` : data.text,
          }))
        },
        onError: () => {
          setFailure('The live voice pipeline reported an error.')
          setPhase('error')
        },
        onDisconnected: () => {
          clientRef.current = null
          clearLevels()
          if (stoppingRef.current || !voiceSessionRef.current) {
            setPhase('off')
            return
          }
          if (
            reconnectAttemptedRef.current
            || voiceSessionRef.current.reconnect_episode_count >= 1
          ) {
            setFailure('The voice transport disconnected after its bounded reconnect episode.')
            setPhase('error')
            return
          }
          setPhase('reconnecting')
          void attemptReconnect()
        },
      },
    })
    clientRef.current = client
    await client.initDevices()
    setDeviceState('ready')
    if (audioDeviceId) client.updateMic(audioDeviceId)
    await client.connect({
      webrtcRequestParams: { endpoint: voiceOfferRequest(session) },
    })
  }

  async function attemptReconnect() {
    const current = voiceSessionRef.current
    if (!current || reconnectingRef.current || reconnectAttemptedRef.current) return
    reconnectingRef.current = true
    reconnectAttemptedRef.current = true
    setFailure(null)
    setPhase('reconnecting')
    try {
      const replacement = await reconnectVoiceSession(
        scope,
        current.voice_session_public_id,
        {
          expected_session_revision: current.session_revision,
          last_acknowledged_room_cursor: roomCursorRef.current,
        },
      )
      voiceSessionRef.current = replacement
      await connectTransport(replacement)
    } catch (error) {
      setFailure(`Reconnect failed: ${errorMessage(error)}`)
      setPhase('error')
    } finally {
      reconnectingRef.current = false
    }
  }

  const stop = async () => {
    if (stoppingRef.current) return
    stoppingRef.current = true
    const client = clientRef.current
    const voiceSession = voiceSessionRef.current
    clientRef.current = null
    voiceSessionRef.current = null
    try {
      if (client) await client.disconnect()
      if (voiceSession) {
        await stopVoiceSession(scope, voiceSession.voice_session_public_id)
      }
    } catch {
      // Stop remains idempotent; server-owned disconnect cleanup is authoritative.
    } finally {
      reconnectAttemptedRef.current = false
      reconnectingRef.current = false
      setPhase('off')
      setCaption(null)
      setInterrupted(false)
      clearLevels()
      stoppingRef.current = false
    }
  }

  useEffect(() => {
    stoppingRef.current = false
    return () => {
      stoppingRef.current = true
      const client = clientRef.current
      const voiceSession = voiceSessionRef.current
      clientRef.current = null
      voiceSessionRef.current = null
      void client?.disconnect()
      if (voiceSession) {
        void stopVoiceSession(scope, voiceSession.voice_session_public_id)
      }
    }
  }, [scope])

  const start = async () => {
    const runtime = selectedRuntime
    if (!runtime) {
      setFailure('Start a provider-backed agent in this room first.')
      setPhase('error')
      return
    }
    if (!selectedProfile) {
      setFailure('This agent has no server-resolved default or assigned Voice Profile.')
      setPhase('error')
      return
    }
    if (!selectedProfile.enabled || !selectedProfile.verified) {
      setFailure('The server-resolved Voice Profile is disabled, stale, or unverified.')
      setPhase('error')
      return
    }
    reconnectAttemptedRef.current = false
    reconnectingRef.current = false
    setFailure(null)
    setCaption(null)
    setInterrupted(false)
    setPhase('connecting')
    try {
      await preflightMicrophone(audioDeviceId, selectedProfile.behavior)
      setDeviceState('ready')
      const created = await createVoiceSession(scope, {
        runtimeSessionPublicId: runtime.runtime_session_id,
        agentPublicId: runtime.actor_id,
        voiceProfilePublicId: selectedProfile.public_id,
        expectedVoiceProfileRevision: selectedProfile.revision,
      })
      voiceSessionRef.current = created
      await connectTransport(created)
    } catch (error) {
      const voiceSession = voiceSessionRef.current
      voiceSessionRef.current = null
      clientRef.current = null
      if (voiceSession) {
        void stopVoiceSession(scope, voiceSession.voice_session_public_id)
      }
      const device = deviceFailure(error)
      setDeviceState(device.state)
      setFailure(device.message)
      setPhase('error')
    }
  }

  const running = !['off', 'error'].includes(phase)
  const level = phase === 'speaking' ? remoteLevel : localLevel
  const appearance = selectedProfile?.behavior.orb_theme ?? 'bars'
  const orbState = phase === 'off'
    ? 'idle'
    : phase === 'reconnecting'
      ? 'connecting'
      : phase
  const profileUnavailable = Boolean(
    selectedRuntime
    && (!selectedProfile || !selectedProfile.enabled || !selectedProfile.verified),
  )
  const loading = runtimeQuery.isLoading || profilesQuery.isLoading || definitionsQuery.isLoading

  return (
    <section
      aria-label="Live voice"
      className={cn('grid min-w-0 gap-3', className)}
      data-device-state={deviceState}
      data-voice-phase={phase}
      data-voice-profile={selectedProfile?.public_id ?? 'unavailable'}
    >
      <div className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3">
        <PdoVoiceOrb
          appearance={appearance}
          label={`${voiceStatusLabel(phase)} voice activity`}
          size={72}
          state={orbState}
          volume={level}
        />
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={cn(
                'size-1.5 shrink-0 rounded-full',
                phase === 'error'
                  ? 'bg-destructive'
                  : running
                    ? 'bg-emerald-500'
                    : 'bg-muted-foreground/45',
              )}
            />
            <span className="text-xs font-medium text-foreground">{voiceStatusLabel(phase)}</span>
            {interrupted ? <Badge variant="secondary">Interrupted</Badge> : null}
            {selectedProfile ? (
              <Badge variant="outline">{selectedProfile.name} · r{selectedProfile.revision}</Badge>
            ) : null}
          </div>
          <p
            aria-live="polite"
            className={cn(
              'mt-1 min-h-5 truncate text-xs leading-5',
              failure ? 'text-destructive' : 'text-muted-foreground',
            )}
            data-testid="live-voice-caption"
          >
            {failure
              ?? (caption
                ? `${caption.speaker === 'you' ? 'You' : 'Agent'}: ${caption.text}`
                : loading
                  ? 'Resolving runtime and Voice Profile…'
                  : profileUnavailable
                    ? 'The assigned Voice Profile is unavailable, stale, or unverified.'
                    : 'Captions appear here while you talk.')}
          </p>
        </div>

        <Button
          aria-label={running ? 'Stop live voice' : 'Start live voice'}
          className="size-10 shrink-0 rounded-full active:scale-95"
          disabled={!running && (loading || !selectedRuntime || profileUnavailable)}
          onClick={() => { void (running ? stop() : start()) }}
          size="icon"
          type="button"
          variant={running ? 'destructive' : 'default'}
        >
          {phase === 'reconnecting' ? (
            <RotateCw className="size-4 motion-safe:animate-spin" />
          ) : running ? (
            <IconPlayerStop className="size-4" />
          ) : (
            <IconPlayerPlay className="ml-0.5 size-4" />
          )}
        </Button>
      </div>

      <label className="grid min-w-0 gap-1 text-[11px] text-muted-foreground">
        Voice agent
        <select
          className="h-8 w-full min-w-0 rounded-lg border border-border/70 bg-background/70 px-2 text-xs text-foreground shadow-[0_1px_3px_rgba(0,0,0,0.08)] outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          disabled={running || eligibleRuntimes.length === 0}
          onChange={(event) => setSelectedRuntimeId(event.target.value)}
          value={selectedRuntime?.runtime_session_id ?? ''}
        >
          {eligibleRuntimes.length === 0 ? <option value="">No provider agent online</option> : null}
          {eligibleRuntimes.map((runtime) => (
            <option key={runtime.runtime_session_id} value={runtime.runtime_session_id}>
              {runtime.actor_id}
            </option>
          ))}
        </select>
      </label>

      {runtimeQuery.isError || profilesQuery.isError || definitionsQuery.isError ? (
        <p className="text-xs text-destructive">
          Voice authority is unavailable. No local fallback was used.
        </p>
      ) : null}

    </section>
  )
}
