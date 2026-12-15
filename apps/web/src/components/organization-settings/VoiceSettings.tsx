import {
  AudioWaveform,
  CheckCircle2,
  CircleAlert,
  Link2,
  Mic2,
  Plus,
  RefreshCcw,
  ShieldCheck,
  Trash2,
  Volume2,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'

import { AiConfigurationPageHeader } from '@/components/organization-settings/AiConfigurationPageHeader'
import type { AiConfigurationLinks } from '@/components/organization-settings/ai-configuration-links'
import { VoiceCatalog } from '@/components/organization-settings/VoiceCatalog'
import {
  VoiceProfileEditor,
  type VoiceProfileEditorValue,
} from '@/components/organization-settings/VoiceProfileEditor'
import { PdoVoiceOrb } from '@/components/voice/PdoVoiceOrb'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import {
  Item,
  ItemContent,
  ItemGroup,
  ItemTitle,
} from '@/components/ui/item'
import { ScrollArea } from '@/components/ui/scroll-area'
import { PageFrame } from '@/components/layout/PageLayout'
import { Skeleton } from '@/components/ui/skeleton'
import {
  useCreateVoiceProfile,
  useDeleteVoiceProfile,
  usePatchVoiceProfile,
  useSetDefaultVoiceProfile,
  useVerifyVoiceProfile,
  useVoiceProfiles,
} from '@/hooks/use-organization-voice'
import { useServiceRoles } from '@/hooks/use-service-roles'
import { notify } from '@/lib/notify'
import type { ServiceRoleItemView } from '@/lib/organization-ai-api'
import { errorMessage } from '@/lib/pdo-api'
import type {
  VoiceAssignmentVersions,
  VoiceProfileResponse,
  VoiceProfileVerificationEvent,
} from '@/lib/organization-voice-api'

const VOICE_ROLE_IDS = [
  'voice.transcription',
  'voice.response',
  'voice.synthesis',
] as const

type VoiceRoleId = (typeof VOICE_ROLE_IDS)[number]

const ROLE_ICON = {
  'voice.transcription': Mic2,
  'voice.response': AudioWaveform,
  'voice.synthesis': Volume2,
} satisfies Record<VoiceRoleId, typeof Mic2>

function isVoiceRoleId(value: string): value is VoiceRoleId {
  return VOICE_ROLE_IDS.includes(value as VoiceRoleId)
}

function targetLabel(target: unknown) {
  if (!target || typeof target !== 'object') return 'Not assigned'
  const value = target as Record<string, unknown>
  const provider = typeof value.provider_id === 'string' ? value.provider_id : ''
  const model = typeof value.model_id === 'string'
    ? value.model_id
    : typeof value.service_id === 'string'
      ? value.service_id
      : ''
  const voice = typeof value.voice_id === 'string' ? ` · ${value.voice_id}` : ''
  return [provider, model].filter(Boolean).join(' · ') + voice || 'Assigned target'
}

function roleVersions(
  items: ReadonlyArray<ServiceRoleItemView> | undefined,
): VoiceAssignmentVersions | null {
  if (!Array.isArray(items)) return null
  const values = new Map<string, number>()
  for (const item of items) {
    const roleId = item.definition.role_id
    const version = item.assignment?.version
    if (isVoiceRoleId(roleId) && typeof version === 'number' && version > 0) {
      values.set(roleId, version)
    }
  }
  if (!VOICE_ROLE_IDS.every((roleId) => values.has(roleId))) return null
  return {
    'voice.transcription': values.get('voice.transcription')!,
    'voice.response': values.get('voice.response')!,
    'voice.synthesis': values.get('voice.synthesis')!,
  }
}

function profileIsStale(
  profile: VoiceProfileResponse,
  versions: VoiceAssignmentVersions | null,
) {
  if (!versions) return true
  return VOICE_ROLE_IDS.some(
    (roleId) => profile.assignment_versions[roleId] !== versions[roleId],
  )
}

function verificationLabel(events: VoiceProfileVerificationEvent[]) {
  const terminal = events.at(-1)
  if (!terminal) return null
  if (terminal.event === 'started') return 'Verification started…'
  if (terminal.event === 'measurement') {
    return `Measured ${terminal.session_affinity_turns} turns · transcript ${terminal.first_transcript_latency_ms}ms · audio ${terminal.first_audio_latency_ms}ms · cancel ${terminal.cancellation_latency_ms}ms`
  }
  return terminal.event === 'passed'
    ? 'Whole-profile verification passed.'
    : `Verification failed${terminal.safe_reason ? `: ${terminal.safe_reason}` : '.'}`
}

function ProfileListItem({
  active,
  onSelect,
  profile,
  stale,
}: {
  active: boolean
  onSelect: () => void
  profile: VoiceProfileResponse
  stale: boolean
}) {
  return (
    <Item
      asChild
      className="w-full cursor-pointer text-left active:scale-[0.99]"
      data-voice-profile={profile.public_id}
      size="default"
      variant={active ? 'muted' : 'outline'}
    >
      <button onClick={onSelect} type="button">
        <ItemContent className="min-w-0 gap-2">
          <span className="flex min-w-0 items-center justify-between gap-2">
            <ItemTitle className="truncate">{profile.name}</ItemTitle>
            {profile.default ? <Badge variant="secondary">Runtime default</Badge> : null}
          </span>
          <span className="flex flex-wrap gap-1.5">
            <Badge variant={profile.enabled ? 'outline' : 'secondary'}>
              {profile.enabled ? 'Enabled' : 'Disabled'}
            </Badge>
            <Badge variant={profile.verified && !stale ? 'outline' : 'secondary'}>
              {stale ? 'Stale' : profile.verified ? 'Verified' : 'Unverified'}
            </Badge>
            <Badge variant="outline">r{profile.revision}</Badge>
          </span>
        </ItemContent>
      </button>
    </Item>
  )
}

export function VoiceSettings({
  links,
  organizationPublicId,
}: {
  links: Pick<AiConfigurationLinks, 'catalog' | 'serviceRoles'>
  organizationPublicId: string
}) {
  const profilesQuery = useVoiceProfiles(organizationPublicId)
  const rolesQuery = useServiceRoles(organizationPublicId)
  const createMutation = useCreateVoiceProfile(organizationPublicId)
  const patchMutation = usePatchVoiceProfile(organizationPublicId)
  const deleteMutation = useDeleteVoiceProfile(organizationPublicId)
  const defaultMutation = useSetDefaultVoiceProfile(organizationPublicId)
  const verifyMutation = useVerifyVoiceProfile(organizationPublicId)
  const [selectedProfileId, setSelectedProfileId] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<VoiceProfileResponse | null>(null)
  const [verificationEvents, setVerificationEvents] = useState<VoiceProfileVerificationEvent[]>([])
  const [actionError, setActionError] = useState<string | null>(null)
  const verificationAbortRef = useRef<AbortController | null>(null)

  const profiles = profilesQuery.data?.items ?? []
  const versions = useMemo(
    () => roleVersions(rolesQuery.data?.items),
    [rolesQuery.data?.items],
  )
  const selectedProfile = profiles.find((profile) => profile.public_id === selectedProfileId)
    ?? profiles.find((profile) => profile.default)
    ?? profiles[0]
    ?? null

  useEffect(() => {
    if (creating || selectedProfileId || profiles.length === 0) return
    setSelectedProfileId(selectedProfile?.public_id ?? null)
  }, [creating, profiles.length, selectedProfile?.public_id, selectedProfileId])

  useEffect(() => () => verificationAbortRef.current?.abort(), [])

  const busy = createMutation.isPending || patchMutation.isPending
  const submitProfile = async (value: VoiceProfileEditorValue) => {
    setActionError(null)
    try {
      if (creating) {
        if (!versions) throw new Error('Assign all three voice Service Roles before creating a profile.')
        const created = await createMutation.mutateAsync({
          ...value,
          expected_assignment_versions: versions,
        })
        setCreating(false)
        setSelectedProfileId(created.public_id)
        notify.success('Voice Profile created.')
      } else if (selectedProfile) {
        const updated = await patchMutation.mutateAsync({
          profilePublicId: selectedProfile.public_id,
          input: {
            ...value,
            expected_revision: selectedProfile.revision,
          },
        })
        setSelectedProfileId(updated.public_id)
        setVerificationEvents([])
        notify.success('Voice Profile saved. Verify it before using it as default.')
      }
    } catch (error) {
      setActionError(errorMessage(error))
    }
  }

  const recaptureAssignments = async () => {
    if (!selectedProfile || !versions) return
    setActionError(null)
    try {
      await patchMutation.mutateAsync({
        profilePublicId: selectedProfile.public_id,
        input: {
          expected_revision: selectedProfile.revision,
          recapture_expected_assignment_versions: versions,
        },
      })
      setVerificationEvents([])
      notify.success('Current Service Role revisions captured.')
    } catch (error) {
      setActionError(errorMessage(error))
    }
  }

  const verify = async () => {
    if (!selectedProfile) return
    verificationAbortRef.current?.abort()
    const controller = new AbortController()
    verificationAbortRef.current = controller
    setVerificationEvents([])
    setActionError(null)
    try {
      await verifyMutation.mutateAsync({
        expectedProfileRevision: selectedProfile.revision,
        onEvent: (event) => setVerificationEvents((current) => [...current, event]),
        profilePublicId: selectedProfile.public_id,
        signal: controller.signal,
      })
    } catch (error) {
      if (!controller.signal.aborted) setActionError(errorMessage(error))
    } finally {
      if (verificationAbortRef.current === controller) verificationAbortRef.current = null
    }
  }

  const setDefault = async () => {
    if (!selectedProfile) return
    setActionError(null)
    try {
      await defaultMutation.mutateAsync({
        profile_public_id: selectedProfile.public_id,
        expected_profile_revision: selectedProfile.revision,
        expected_default_revision: profilesQuery.data?.default_revision ?? 0,
      })
      notify.success('Default Voice Profile updated.')
    } catch (error) {
      setActionError(errorMessage(error))
    }
  }

  const confirmDelete = async () => {
    if (!deleteTarget) return
    setActionError(null)
    try {
      await deleteMutation.mutateAsync({
        expectedRevision: deleteTarget.revision,
        profilePublicId: deleteTarget.public_id,
      })
      if (selectedProfileId === deleteTarget.public_id) setSelectedProfileId(null)
      setDeleteTarget(null)
      notify.success('Voice Profile deleted.')
    } catch (error) {
      setActionError(errorMessage(error))
      setDeleteTarget(null)
    }
  }

  const roleItems = (rolesQuery.data?.items ?? []).filter((item) =>
    isVoiceRoleId(item.definition.role_id),
  )
  const selectedStale = selectedProfile ? profileIsStale(selectedProfile, versions) : false
  const verificationStatus = verificationLabel(verificationEvents)

  return (
    <section
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
      data-settings-page="voice-library"
      data-testid="voice-library-settings"
    >
      <ScrollArea className="min-h-0 flex-1">
        <PageFrame pageId="admin-voice" as="div">
      <AiConfigurationPageHeader
        embedded
        description="Create reusable organization Voice Profiles from exact voice Service Role revisions, behavior, and verification."
        title="Voice Library"
      />


      {profilesQuery.isError || rolesQuery.isError ? (
        <Alert variant="destructive">
          <CircleAlert className="size-4" />
          <AlertTitle>Voice settings unavailable</AlertTitle>
          <AlertDescription>
            The profile or Service Role authority could not be loaded. No fallback configuration was used.
          </AlertDescription>
        </Alert>
      ) : null}

      {actionError ? (
        <Alert variant="destructive">
          <CircleAlert className="size-4" />
          <AlertTitle>Voice operation failed</AlertTitle>
          <AlertDescription>{actionError}</AlertDescription>
        </Alert>
      ) : null}

      <section aria-labelledby="voice-role-authority-title" className="grid gap-3">
        <div>
          <h2 className="text-sm font-semibold" id="voice-role-authority-title">Execution authority</h2>
          <p className="mt-0.5 text-xs leading-5 text-muted-foreground">
            These assignments are read-only here. Profiles capture their exact versions and fail closed when they drift.
          </p>
        </div>
        <div className="grid gap-3 md:grid-cols-3">
          {rolesQuery.isLoading ? (
            Array.from({ length: 3 }, (_, index) => (
              <Skeleton className="h-32 rounded-xl" key={index} />
            ))
          ) : VOICE_ROLE_IDS.map((roleId) => {
            const item = roleItems.find((candidate) => candidate.definition.role_id === roleId)
            const Icon = ROLE_ICON[roleId]
            return (
              <Card className="gap-3 py-4" key={roleId}>
                <CardHeader className="grid-cols-[1fr_auto] px-4">
                  <div className="flex min-w-0 items-center gap-2">
                    <Icon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                    <div className="min-w-0">
                      <CardTitle className="truncate text-sm">
                        {item?.definition.display_name ?? roleId}
                      </CardTitle>
                      <CardDescription className="truncate text-xs">{roleId}</CardDescription>
                    </div>
                  </div>
                  <Badge variant={item?.resolution.eligible ? 'secondary' : 'outline'}>
                    {item?.resolution.eligible ? 'Ready' : 'Needs setup'}
                  </Badge>
                </CardHeader>
                <CardContent className="grid gap-3 px-4">
                  <p className="min-h-10 text-xs leading-5 text-muted-foreground">
                    {targetLabel(item?.assignment?.target)}
                  </p>
                  <div className="flex flex-wrap gap-2 text-xs">
                  <Link
                    className="inline-flex items-center gap-1 text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
                    to={links.catalog}
                  >
                    AI Catalog <Link2 className="size-3" />
                  </Link>
                  <Link
                    className="inline-flex items-center gap-1 text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
                    to={links.serviceRoles}
                  >
                    Service Roles <Link2 className="size-3" />
                  </Link>
                  </div>
                </CardContent>
              </Card>
            )
          })}
        </div>
      </section>

      <section aria-labelledby="voice-profiles-title" className="grid gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold" id="voice-profiles-title">Voice Profiles</h2>
            <p className="mt-0.5 text-xs leading-5 text-muted-foreground">
              Each profile combines the captured transcription, response-model, and synthesis assignments with reusable voice behavior.
            </p>
          </div>
          <Button
            disabled={!versions || creating}
            onClick={() => {
              setCreating(true)
              setVerificationEvents([])
              setActionError(null)
            }}
            size="sm"
            type="button"
          >
            <Plus className="size-4" />
            New profile
          </Button>
        </div>

        {!versions && !rolesQuery.isLoading ? (
          <Alert>
            <CircleAlert className="size-4" />
            <AlertTitle>All three Service Roles are required</AlertTitle>
            <AlertDescription>
              Assign transcription, response, and synthesis in Service Roles before creating or recapturing a profile.
            </AlertDescription>
          </Alert>
        ) : null}

        <div className="grid min-w-0 gap-4 lg:grid-cols-[260px_minmax(0,1fr)]">
          <aside aria-label="Voice Profiles">
            {profilesQuery.isLoading ? (
              <div className="grid gap-2">
                <Skeleton className="h-24 rounded-lg" />
                <Skeleton className="h-24 rounded-lg" />
              </div>
            ) : profiles.length ? (
              <ItemGroup className="gap-2">
                {profiles.map((profile) => (
                  <ProfileListItem
                    active={!creating && selectedProfile?.public_id === profile.public_id}
                    key={profile.public_id}
                    onSelect={() => {
                      setCreating(false)
                      setSelectedProfileId(profile.public_id)
                      setVerificationEvents([])
                      setActionError(null)
                    }}
                    profile={profile}
                    stale={profileIsStale(profile, versions)}
                  />
                ))}
              </ItemGroup>
            ) : (
              <Empty className="min-h-40 border border-dashed p-4">
                <EmptyMedia variant="icon"><AudioWaveform aria-hidden="true" /></EmptyMedia>
                <EmptyHeader>
                  <EmptyTitle className="text-sm">No Voice Profiles</EmptyTitle>
                  <EmptyDescription>Create one after all three voice roles are ready.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            )}
          </aside>

          <Card className="min-w-0 gap-0 py-0">
            <CardContent className="p-4 sm:p-5">
            {creating ? (
              <VoiceProfileEditor
                busy={busy}
                onCancel={() => setCreating(false)}
                onSubmit={(value) => { void submitProfile(value) }}
              />
            ) : selectedProfile ? (
              <div className="grid gap-5">
                <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border/70 pb-4">
                  <div className="flex min-w-0 items-center gap-3">
                    <PdoVoiceOrb
                      appearance={selectedProfile.behavior.orb_theme ?? 'bars'}
                      label={`${selectedProfile.name} Orb preview`}
                      size={64}
                      state="idle"
                    />
                    <div className="min-w-0">
                      <h3 className="truncate text-base font-semibold">{selectedProfile.name}</h3>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        Revision {selectedProfile.revision} · {selectedProfile.public_id}
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      disabled={!versions || patchMutation.isPending}
                      onClick={() => { void recaptureAssignments() }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      <RefreshCcw className="size-4" />
                      Recapture roles
                    </Button>
                    <Button
                      disabled={verifyMutation.isPending || selectedStale || !selectedProfile.enabled}
                      onClick={() => { void verify() }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      <ShieldCheck className="size-4" />
                      {verifyMutation.isPending ? 'Verifying…' : 'Verify'}
                    </Button>
                    <Button
                      disabled={
                        defaultMutation.isPending
                        || selectedProfile.default
                        || !selectedProfile.verified
                        || selectedStale
                        || !selectedProfile.enabled
                      }
                      onClick={() => { void setDefault() }}
                      size="sm"
                      type="button"
                    >
                      <CheckCircle2 className="size-4" />
                      {selectedProfile.default ? 'Default' : 'Make default'}
                    </Button>
                    <Button
                      aria-label={`Delete ${selectedProfile.name}`}
                      disabled={deleteMutation.isPending || selectedProfile.default}
                      onClick={() => setDeleteTarget(selectedProfile)}
                      size="icon-sm"
                      type="button"
                      variant="ghost"
                    >
                      <Trash2 className="size-4" />
                    </Button>
                  </div>
                </header>

                {selectedStale ? (
                  <Alert>
                    <CircleAlert className="size-4" />
                    <AlertTitle>Captured Service Roles are stale</AlertTitle>
                    <AlertDescription>
                      Recapture the current assignment versions, then run whole-profile verification again.
                    </AlertDescription>
                  </Alert>
                ) : null}

                {verificationStatus ? (
                  <Alert variant={verificationEvents.at(-1)?.event === 'failed' ? 'destructive' : 'default'}>
                    <ShieldCheck className="size-4" />
                    <AlertTitle>Verification</AlertTitle>
                    <AlertDescription>{verificationStatus}</AlertDescription>
                  </Alert>
                ) : null}

                <VoiceProfileEditor
                  busy={busy}
                  key={`${selectedProfile.public_id}:${selectedProfile.revision}`}
                  onSubmit={(value) => { void submitProfile(value) }}
                  profile={selectedProfile}
                />
              </div>
            ) : (
              <Empty className="min-h-56">
                <EmptyMedia variant="icon"><AudioWaveform aria-hidden="true" /></EmptyMedia>
                <EmptyHeader>
                  <EmptyTitle className="text-sm">No profile selected</EmptyTitle>
                  <EmptyDescription>Create a profile after all three voice Service Roles are ready.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            )}
            </CardContent>
          </Card>
        </div>
      </section>

          <VoiceCatalog organizationPublicId={organizationPublicId} />
        </PageFrame>
      </ScrollArea>

      <AlertDialog onOpenChange={(open) => { if (!open) setDeleteTarget(null) }} open={Boolean(deleteTarget)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete Voice Profile?</AlertDialogTitle>
            <AlertDialogDescription>
              {deleteTarget?.name} will be removed. Default or in-use profiles remain protected by the server.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => { void confirmDelete() }}>
              Delete profile
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  )
}
