'use client'

import { useMemo } from 'react'
import { Check, ChevronDown, MessageSquare, Phone, Users } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { GroupParticipant } from '@/lib/group-chat'
import './group-chat-controls.css'

type GroupChatControlsProps = {
  members: GroupParticipant[]
  draft: string
  onMention: (value: string) => void
  onText: () => void
  onCall: () => void
  readOnly: boolean
}

type AgentChoice = {
  member: GroupParticipant
  label: string
  handle: string | null
  cue: string
  mentionable: boolean
}

const mentionHandle = /^[\p{L}\p{N}_-]+$/u
const roleLabels: Record<NonNullable<GroupParticipant['role']>, string> = {
  owner: 'Owner',
  editor: 'Editor',
  viewer: 'Viewer',
}

function escapeRegExp(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Match a complete @handle without treating an email-like token as a mention. */
function draftHasMention(draft: string, handle: string | null) {
  if (!handle) return false
  const pattern = new RegExp(
    `(?:^|[^\\p{L}\\p{N}_.%+\\-@])@${escapeRegExp(handle)}(?![\\p{L}\\p{N}_@-]|\\.[\\p{L}\\p{N}])`,
    'iu',
  )
  return pattern.test(draft)
}

function readHandle(member: GroupParticipant) {
  if (member.kind !== 'agent' || typeof member.mention !== 'string') return null
  const handle = member.mention.trim()
  return mentionHandle.test(handle) ? handle : null
}

function initialFor(value: string) {
  return Array.from(value.trim())[0]?.toLocaleUpperCase() ?? '?'
}

function stateCue(state: GroupParticipant['state']) {
  if (state === 'offline') return 'Offline · unavailable'
  if (state === 'draft') return 'Draft · unavailable'
  if (state === 'ambiguous') return 'Ambiguous · unavailable'
  return 'Unavailable'
}

export function GroupChatControls({
  members,
  draft,
  onMention,
  onText,
  onCall,
  readOnly,
}: GroupChatControlsProps) {
  const choices = useMemo<AgentChoice[]>(() => {
    const agents = (members ?? []).filter((member) => member.kind === 'agent')
    const handleCounts = new Map<string, number>()
    for (const member of agents) {
      const handle = readHandle(member)
      if (!handle) continue
      const key = handle.toLocaleLowerCase()
      handleCounts.set(key, (handleCounts.get(key) ?? 0) + 1)
    }

    return agents
      .map<AgentChoice>((member) => {
        const label = (member.label || member.mention || 'Agent').trim() || 'Agent'
        const handle = readHandle(member)
        const available = member.state === 'available' || (member.state === undefined && Boolean(handle))
        const conflict = Boolean(handle && (handleCounts.get(handle.toLocaleLowerCase()) ?? 0) > 1)
        const mentionable = Boolean(handle) && available && !conflict
        const role = member.role ? roleLabels[member.role] : null
        let cue: string
        if (!handle) {
          cue = member.state === 'offline' || member.state === 'draft' || member.state === 'ambiguous'
            ? stateCue(member.state)
            : 'No mention handle · unavailable'
        } else if (conflict) {
          cue = 'Handle conflict · unavailable'
        } else if (!available) {
          cue = stateCue(member.state)
        } else {
          cue = `${role ? `${role} · ` : ''}@${handle} · Available`
        }
        return { member, label, handle, cue, mentionable }
      })
      .sort((left, right) =>
        Number(right.mentionable) - Number(left.mentionable)
        || left.label.localeCompare(right.label, undefined, { sensitivity: 'base' })
        || left.member.key.localeCompare(right.member.key),
      )
  }, [members])

  const availableChoices = choices.filter((choice) => choice.mentionable)
  const missingAvailable = availableChoices.filter((choice) => !draftHasMention(draft, choice.handle))
  const allMentionValue = missingAvailable.map((choice) => `@${choice.handle}`).join(' ')
  const allCue = availableChoices.length === 0
    ? 'No connected agents available'
    : missingAvailable.length === 0
      ? 'All available agents mentioned'
      : missingAvailable.map((choice) => `@${choice.handle}`).join(' ')
  const readOnlyTitle = readOnly ? 'View only' : undefined

  const insertMention = (choice: AgentChoice) => {
    if (readOnly || !choice.mentionable || !choice.handle) return
    if (draftHasMention(draft, choice.handle)) return
    onMention(`@${choice.handle}`)
  }

  const insertAllAvailable = () => {
    if (readOnly || !allMentionValue) return
    onMention(allMentionValue)
  }

  return (
    <div className="pdo-group-chat-controls" role="group" aria-label="Message options" data-testid="group-chat-controls">
      <div className="pdo-group-chat-controls__modes">
        <Button
          aria-label="Text"
          className="pdo-group-chat-control"
          data-testid="group-chat-text"
          disabled={readOnly}
          onClick={() => {
            if (!readOnly) onText()
          }}
          size="xs"
          title={readOnly ? readOnlyTitle : 'Text in this thread'}
          type="button"
          variant="ghost"
        >
          <MessageSquare aria-hidden="true" className="pdo-group-control-icon" />
          <span>Text</span>
        </Button>
        <Button
          aria-label="Call"
          className="pdo-group-chat-control"
          data-testid="group-chat-call"
          disabled={readOnly}
          onClick={() => {
            if (!readOnly) onCall()
          }}
          size="xs"
          title={readOnly ? readOnlyTitle : 'Calling isn’t available yet.'}
          type="button"
          variant="ghost"
        >
          <Phone aria-hidden="true" className="pdo-group-control-icon" />
          <span>Call</span>
        </Button>
      </div>

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            aria-label={availableChoices.length > 0
              ? `To: mention connected agents (${availableChoices.length} available)`
              : 'To: no connected agents available'}
            className="pdo-group-chat-control pdo-group-to-trigger"
            data-testid="group-chat-to"
            disabled={readOnly}
            size="xs"
            title={readOnly ? readOnlyTitle : 'Mention connected agents in this thread'}
            type="button"
            variant="ghost"
          >
            <Users aria-hidden="true" className="pdo-group-control-icon" />
            <span className="pdo-group-to-prefix">To</span>
            <span className="pdo-group-to-summary">
              {availableChoices.length > 0 ? 'Mention agents' : 'No agents available'}
            </span>
            <ChevronDown aria-hidden="true" className="pdo-group-chevron" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          align="start"
          aria-label="Mention agents in this thread"
          className="pdo-group-to-menu"
          side="top"
          sideOffset={6}
        >
          <DropdownMenuGroup>
            <DropdownMenuLabel className="pdo-group-menu-label">Mention agents</DropdownMenuLabel>
          </DropdownMenuGroup>
          <p className="pdo-group-menu-note">
            Everyone in this thread sees your message. Mentions notify connected agents.
          </p>
          {choices.length === 0 ? (
            <div className="pdo-group-menu-empty" role="status">No agents in this thread yet.</div>
          ) : (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="pdo-group-mention-item pdo-group-mention-all"
                data-testid="group-mention-all"
                disabled={readOnly || availableChoices.length === 0 || missingAvailable.length === 0}
                onSelect={insertAllAvailable}
              >
                <span className="pdo-group-mention-avatar pdo-group-mention-all-icon" aria-hidden="true">
                  <Users className="size-3" />
                </span>
                <span className="pdo-group-mention-main">
                  <span className="pdo-group-mention-name">All available</span>
                  <span className="pdo-group-mention-cue">{allCue}</span>
                </span>
                {availableChoices.length > 0 && missingAvailable.length === 0 ? (
                  <Check aria-hidden="true" className="pdo-group-mention-check" />
                ) : null}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              {choices.map((choice) => {
                const alreadyMentioned = draftHasMention(draft, choice.handle)
                const disabled = readOnly || !choice.mentionable || alreadyMentioned
                const cue = alreadyMentioned
                  ? `${choice.handle ? `@${choice.handle} · ` : ''}Already mentioned`
                  : choice.cue
                return (
                  <DropdownMenuItem
                    className="pdo-group-mention-item"
                    data-testid={`group-mention-${choice.member.key}`}
                    disabled={disabled}
                    key={`${choice.member.kind}:${choice.member.key}`}
                    onSelect={() => insertMention(choice)}
                  >
                    <span className="pdo-group-mention-avatar" aria-hidden="true">
                      {initialFor(choice.label)}
                    </span>
                    <span className="pdo-group-mention-main">
                      <span className="pdo-group-mention-name">{choice.label}</span>
                      <span className="pdo-group-mention-cue">{cue}</span>
                    </span>
                    {alreadyMentioned ? (
                      <Check aria-hidden="true" className="pdo-group-mention-check" />
                    ) : null}
                  </DropdownMenuItem>
                )
              })}
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
