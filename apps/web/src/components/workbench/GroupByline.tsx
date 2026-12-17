import type { ReactNode } from 'react'

import { participantTone, type GroupParticipant } from '@/lib/group-chat'

import './group-byline.css'

const roleLabels: Record<NonNullable<GroupParticipant['role']>, string> = {
  owner: 'Owner',
  editor: 'Editor',
  viewer: 'Viewer',
}

const stateLabels: Record<NonNullable<GroupParticipant['state']>, string> = {
  available: 'Available',
  offline: 'Offline',
  draft: 'Draft',
  ambiguous: 'Ambiguous',
}

function suppliedLabel(member: GroupParticipant | undefined, label: string) {
  return label.trim() || member?.label?.trim() || ''
}

function avatarName(member: GroupParticipant | undefined, label: string) {
  const supplied = suppliedLabel(member, label)
  if (supplied && supplied.toLocaleLowerCase() !== 'you') return supplied
  return member?.label?.trim() || supplied
}

function avatarInitials(value: string) {
  const cleaned = value.trim().replace(/^@+/u, '')
  if (!cleaned) return ''
  const words = cleaned.split(/\s+/u).filter(Boolean)
  if (!words.length) return ''
  const first = Array.from(words[0])[0] ?? ''
  const last = words.length > 1 ? Array.from(words[words.length - 1])[0] ?? '' : ''
  return (first + last).toLocaleUpperCase()
}

function agentCue(state: GroupParticipant['state'] | undefined) {
  return state ? `Agent · ${stateLabels[state]}` : 'Agent'
}

export function GroupAvatar({ member, label }: { member?: GroupParticipant; label: string }) {
  const displayName = suppliedLabel(member, label)
  const initials = avatarInitials(avatarName(member, label))
  const tone = participantTone(member ?? { kind: 'person', key: label, label })
  const available = member?.state === 'available'

  return (
    <span className="pdo-group-avatar-wrap" data-slot="group-avatar">
      <span
        className="pdo-group-avatar"
        data-kind={member?.kind}
        data-tone={tone}
        aria-hidden="true"
      >
        <span className="pdo-group-avatar-initials">{initials}</span>
      </span>
      {available ? (
        <span
          className="pdo-group-presence"
          role="img"
          aria-label={`${displayName || label} is available`}
          title="Available"
        />
      ) : null}
    </span>
  )
}

export function GroupByline({
  member,
  kind,
  label,
  isSelf,
  time,
  reply,
}: {
  member?: GroupParticipant
  kind?: 'person' | 'agent'
  label: string
  isSelf: boolean
  time?: string
  reply?: ReactNode
}) {
  const displayName = suppliedLabel(member, label)
  const resolvedKind = member?.kind ?? kind
  const role = member?.role
  const state = member?.state
  const showSelfCue = isSelf && displayName.toLocaleLowerCase() !== 'you'
  const timestamp = time?.trim()

  return (
    <div
      className="pdo-group-byline"
      data-slot="group-byline"
      data-kind={resolvedKind}
      data-self={isSelf ? 'true' : undefined}
    >
      <span className="pdo-group-byline-name" title={displayName || undefined}>{displayName}</span>
      {role ? <span className="pdo-group-role" data-role={role}>{roleLabels[role]}</span> : null}
      {showSelfCue ? <span className="pdo-group-self">You</span> : null}
      {resolvedKind === 'agent' ? (
        <span className="pdo-group-identity" data-state={state ?? 'unknown'}>
          {state ? <span className="pdo-group-state-dot" aria-hidden="true" /> : null}
          {agentCue(state)}
        </span>
      ) : null}
      {timestamp ? <time className="pdo-group-time">{timestamp}</time> : null}
      {reply ? <span className="pdo-group-byline-reply">{reply}</span> : null}
    </div>
  )
}

export function GroupDelivery({ names }: { names: string[] }) {
  const queued = names.map(name => name.trim()).filter(Boolean)
  if (!queued.length) return null

  return (
    <div className="pdo-group-delivery" data-slot="group-delivery" role="group" aria-label="Delivery status">
      <span className="pdo-group-delivery-label">Queued for</span>
      <span className="pdo-group-delivery-names">{queued.join(', ')}</span>
    </div>
  )
}
