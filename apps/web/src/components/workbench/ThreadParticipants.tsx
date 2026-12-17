import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { ChevronDown, MessageSquare, Phone, Users } from 'lucide-react'

import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import {
  Popover,
  PopoverContent,
  PopoverDescription,
  PopoverTitle,
  PopoverTrigger,
} from '@/components/ui/popover'
import { participantTone, type GroupParticipant } from '@/lib/group-chat'
import './thread-participants.css'

type ThreadParticipantsProps = {
  members: GroupParticipant[]
  selfKey: string
  onText: (member: GroupParticipant) => void
  onCall: (member: GroupParticipant) => void
  readOnly: boolean
}

type AgentAvailability = 'available' | 'offline' | 'draft' | 'ambiguous' | 'unavailable'

const ROLE_LABELS: Record<NonNullable<GroupParticipant['role']>, string> = {
  owner: 'Owner',
  editor: 'Editor',
  viewer: 'Viewer',
}

const AVAILABILITY_LABELS: Record<AgentAvailability, string> = {
  available: 'Available',
  offline: 'Offline',
  draft: 'Draft',
  ambiguous: 'Ambiguous name',
  unavailable: 'Unavailable',
}

const nameCollator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true })
const SHORT_VIEWPORT_QUERY = '(max-height: 680px)'

function agentAvailability(member: GroupParticipant): AgentAvailability {
  switch (member.state) {
    case 'available':
    case 'offline':
    case 'draft':
    case 'ambiguous':
      return member.state
    default:
      return 'unavailable'
  }
}

function roleLabel(member: GroupParticipant): string {
  if (member.kind === 'agent') return 'Agent'
  return member.role ? ROLE_LABELS[member.role] : 'Member'
}

function participantMeta(member: GroupParticipant): string {
  if (member.kind === 'person') return roleLabel(member)
  return `Agent · ${AVAILABILITY_LABELS[agentAvailability(member)]}`
}

function initialsFor(member: GroupParticipant): string {
  const parts = member.label.trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return '?'
  const first = Array.from(parts[0])[0] ?? '?'
  if (parts.length === 1) return first.toLocaleUpperCase()
  const last = Array.from(parts[parts.length - 1])[0] ?? ''
  return `${first}${last}`.toLocaleUpperCase()
}

function compareMembers(left: GroupParticipant, right: GroupParticipant): number {
  const labelOrder = nameCollator.compare(left.label, right.label)
  if (labelOrder !== 0) return labelOrder
  const kindOrder = left.kind.localeCompare(right.kind)
  if (kindOrder !== 0) return kindOrder
  return left.key.localeCompare(right.key)
}

function memberNote(
  member: GroupParticipant,
  isSelf: boolean,
  readOnly: boolean,
  availability: AgentAvailability | null,
): string {
  if (isSelf) {
    return readOnly
      ? 'This is you in this thread. You have read-only access here.'
      : 'This is you in this thread.'
  }
  if (readOnly) return 'Read-only view. Text in this thread is disabled for viewers.'
  if (member.kind === 'agent') {
    if (availability === 'available') {
      return 'Text adds an agent mention to your shared draft.'
    }
    if (availability === 'draft') return `${member.label} is still a draft and cannot be mentioned yet.`
    if (availability === 'ambiguous') {
      return `${member.label} has an ambiguous name, so mentions stay disabled until it is clarified.`
    }
    if (availability === 'offline') return `${member.label} is offline and cannot be mentioned right now.`
    return `${member.label} is unavailable for an in-thread mention right now.`
  }
  return 'Text addresses this person in your draft. The whole project can read your message.'
}

function ParticipantAvatar({
  member,
  large = false,
}: {
  member: GroupParticipant
  large?: boolean
}) {
  const availability = member.kind === 'agent' ? agentAvailability(member) : null
  return (
    <span className="pdo-team-avatar-wrap" aria-hidden="true">
      <Avatar className={`pdo-team-avatar${large ? ' pdo-team-avatar--large' : ''}`}>
        <AvatarFallback
          className={`pdo-team-avatar-fallback pdo-team-avatar-tone-${participantTone(member)}`}
        >
          {initialsFor(member)}
        </AvatarFallback>
      </Avatar>
      {availability ? (
        <span
          className="pdo-team-presence"
          data-state={availability}
        />
      ) : null}
    </span>
  )
}

function MemberPopoverBody({
  member,
  isSelf,
  readOnly,
  canText,
  textDisabledReason,
  onText,
  onCall,
}: {
  member: GroupParticipant
  isSelf: boolean
  readOnly: boolean
  canText: boolean
  textDisabledReason: string | undefined
  onText: () => void
  onCall: () => void
}) {
  const [contactFeedback, setContactFeedback] = useState<string | null>(null)
  const availability = member.kind === 'agent' ? agentAvailability(member) : null
  const meta = participantMeta(member)
  const safeMention =
    member.kind === 'agent' && availability === 'available' && member.mention?.trim()
      ? `@${member.mention.trim()}`
      : null
  const note = memberNote(member, isSelf, readOnly, availability)

  return (
    <>
      <div className="pdo-team-popover-head">
        <ParticipantAvatar member={member} large />
        <div className="pdo-team-popover-identity">
          <PopoverTitle className="pdo-team-popover-name">
            {member.label}
            {isSelf ? <span className="pdo-team-popover-you">You</span> : null}
          </PopoverTitle>
          <div className="pdo-team-popover-meta">
            <span>{meta}</span>
            {safeMention ? <span className="pdo-team-popover-mention">{safeMention}</span> : null}
          </div>
        </div>
      </div>

      <PopoverDescription className="pdo-team-popover-note">{note}</PopoverDescription>

      {!isSelf ? (
        <div className="pdo-team-popover-actions">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="pdo-team-action"
            disabled={!canText}
            title={textDisabledReason}
            onClick={onText}
          >
            <MessageSquare aria-hidden="true" className="size-3.5" />
            Text
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="pdo-team-action"
            title={`Call ${member.label}`}
            onClick={onCall}
          >
            <Phone aria-hidden="true" className="size-3.5" />
            Call
          </Button>
        </div>
      ) : null}

      {!isSelf && member.kind === 'person' ? (
        <div className="pdo-team-contact">
          <span className="pdo-team-contact-label">Outside this thread</span>
          <div className="pdo-team-contact-actions">
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="pdo-team-contact-button"
              title="No email address is shared in this thread"
              onClick={() => setContactFeedback('No email address has been shared.')}
            >
              Email
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="pdo-team-contact-button"
              title="WhatsApp isn’t connected"
              onClick={() => setContactFeedback('WhatsApp isn’t connected.')}
            >
              WhatsApp
            </Button>
          </div>
          <p className="pdo-team-contact-feedback" role="status" aria-live="polite">
            {contactFeedback ?? 'No email or WhatsApp contact is shared here.'}
          </p>
        </div>
      ) : null}
    </>
  )
}

function ParticipantRow({
  member,
  isSelf,
  open,
  readOnly,
  onOpenChange,
  onRequestOpen,
  onRequestClose,
  onText,
  onCall,
}: {
  member: GroupParticipant
  isSelf: boolean
  open: boolean
  readOnly: boolean
  onOpenChange: (next: boolean, reason: string) => void
  onRequestOpen: () => void
  onRequestClose: () => void
  onText: (member: GroupParticipant) => void
  onCall: (member: GroupParticipant) => void
}) {
  const triggerId = useId()
  const pointerFocus = useRef(false)
  const lastCloseAt = useRef(0)
  const wasOpen = useRef(open)
  if (wasOpen.current && !open) lastCloseAt.current = Date.now()
  wasOpen.current = open
  const availability = member.kind === 'agent' ? agentAvailability(member) : null
  const meta = participantMeta(member)
  const canText = !readOnly && !isSelf && (member.kind === 'person' || availability === 'available')
  const textDisabledReason = canText
    ? undefined
    : readOnly
      ? 'Text is disabled for read-only viewers.'
      : isSelf
        ? undefined
        : `${member.label} is unavailable for an in-thread mention right now.`

  return (
    <li className="pdo-team-row">
      <Popover
        open={open}
        onOpenChange={(next, details) => {
          if (!next) lastCloseAt.current = Date.now()
          onOpenChange(next, details.reason)
        }}
        modal={false}
        triggerId={triggerId}
      >
        <PopoverTrigger asChild id={triggerId} openOnHover delay={220} closeDelay={140}>
          <button
            id={triggerId}
            type="button"
            className="pdo-team-member"
            data-open={open ? 'true' : 'false'}
            aria-expanded={open}
            aria-label={`View details for ${member.label}${isSelf ? ' (you)' : ''}: ${meta}`}
            onPointerDown={() => {
              pointerFocus.current = true
            }}
            onPointerUp={() => {
              pointerFocus.current = false
            }}
            onPointerCancel={() => {
              pointerFocus.current = false
            }}
            onFocus={() => {
              if (pointerFocus.current) {
                pointerFocus.current = false
                return
              }
              if (Date.now() - lastCloseAt.current < 350) return
              onRequestOpen()
            }}
          >
            <ParticipantAvatar member={member} />
            <span className="pdo-team-member-copy">
              <span className="pdo-team-member-name-row">
                <span className="pdo-team-member-name">{member.label}</span>
                {isSelf ? <span className="pdo-team-you">You</span> : null}
              </span>
              <span className="pdo-team-member-meta">{meta}</span>
            </span>
          </button>
        </PopoverTrigger>
        <PopoverContent
          side="right"
          align="start"
          sideOffset={10}
          className="pdo-team-popover"
        >
          <MemberPopoverBody
            member={member}
            isSelf={isSelf}
            readOnly={readOnly}
            canText={canText}
            textDisabledReason={textDisabledReason}
            onText={() => {
              lastCloseAt.current = Date.now()
              onRequestClose()
              onText(member)
            }}
            onCall={() => {
              lastCloseAt.current = Date.now()
              onRequestClose()
              onCall(member)
            }}
          />
        </PopoverContent>
      </Popover>
    </li>
  )
}

export function ThreadParticipants({
  members,
  selfKey,
  onText,
  onCall,
  readOnly,
}: ThreadParticipantsProps) {
  const listId = useId()
  const [expanded, setExpanded] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return true
    return !window.matchMedia(SHORT_VIEWPORT_QUERY).matches
  })
  const [openKey, setOpenKey] = useState<string | null>(null)
  const openReason = useRef<string>('')

  const sortedMembers = useMemo(() => [...members].sort(compareMembers), [members])

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(SHORT_VIEWPORT_QUERY)
    if (typeof query.addEventListener !== 'function') return
    const handleChange = (event: MediaQueryListEvent) => {
      if (!event.matches) return
      setOpenKey(null)
      openReason.current = ''
      setExpanded(false)
    }
    query.addEventListener('change', handleChange)
    return () => query.removeEventListener('change', handleChange)
  }, [])

  const closePopover = () => {
    openReason.current = ''
    setOpenKey(null)
  }

  const openMember = (key: string, reason: string) => {
    openReason.current = reason
    setOpenKey(key)
  }

  const handleOpenChange = (
    member: GroupParticipant,
    next: boolean,
    reason: string,
  ) => {
    if (next) {
      openMember(member.key, reason)
      return
    }
    if (openKey !== member.key) return
    if (reason === 'trigger-press' && openReason.current !== 'trigger-press') return
    closePopover()
  }

  const toggleExpanded = () => {
    if (expanded) {
      closePopover()
      setExpanded(false)
    } else {
      setExpanded(true)
    }
  }

  return (
    <section
      className="pdo-team"
      aria-label="Project team"
      data-collapsed={expanded ? 'false' : 'true'}
    >
      <button
        type="button"
        className="pdo-team-header"
        aria-expanded={expanded}
        aria-controls={listId}
        onClick={toggleExpanded}
      >
        <Users aria-hidden="true" className="pdo-team-icon" />
        <span className="pdo-team-title">Team</span>
        <span className="pdo-team-count">{sortedMembers.length}</span>
        <ChevronDown
          aria-hidden="true"
          className="pdo-team-chevron"
          data-expanded={expanded ? 'true' : 'false'}
        />
      </button>
      <div id={listId} className="pdo-team-body" hidden={!expanded}>
        {sortedMembers.length === 0 ? (
          <p className="pdo-team-empty" role="status">
            No team members are listed in this thread yet.
          </p>
        ) : (
          <ul className="pdo-team-list" role="list">
            {sortedMembers.map((member) => {
              const isSelf = member.key === selfKey
              return (
                <ParticipantRow
                  key={member.key}
                  member={member}
                  isSelf={isSelf}
                  open={openKey === member.key}
                  readOnly={readOnly}
                  onOpenChange={(next, reason) => handleOpenChange(member, next, reason)}
                  onRequestOpen={() => openMember(member.key, 'focus')}
                  onRequestClose={closePopover}
                  onText={onText}
                  onCall={onCall}
                />
              )
            })}
          </ul>
        )}
      </div>
    </section>
  )
}
