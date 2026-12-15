/**
 * Chat attachment helpers — upload via real API, display via AI Elements shapes.
 * No hand-rolled attachment chrome; AttachmentData matches ai-elements/attachments.
 */

import type { FileUIPart } from 'ai'
import { nanoid } from 'nanoid'

import type { AttachmentData } from '@/components/ai-elements/attachments'

/** Server-stored attachment as returned/persisted on room messages. */
export type RoomAttachment = {
  name?: string
  url: string
  mediaType?: string
  storage?: string
}

export type UploadImageResponse = {
  name?: string
  url: string
  storage?: string
}

export type ComposerRoomMessageEnvelope = {
  input: {
    attachments: RoomAttachment[]
    metadata?: { card: 'plan'; is_plan: true; kind: 'plan' }
    msgType: 'chat' | 'plan'
    text: string
  }
}

export type ComposerPlanReservation = Readonly<{
  chatHash: string
  revision: number
}>

/**
 * Synchronous ownership for the one-shot Plan selection. The revision makes an
 * async submission unable to restore or clear a selection changed by a later
 * chat transition or composer action.
 */
export function createComposerPlanSelectionStore(initialChatHash: string | null = null) {
  let chatHash = initialChatHash
  let revision = 0

  return {
    getChatHash: () => chatHash,
    reserve(activeChatHash: string): ComposerPlanReservation | null {
      revision += 1
      if (!activeChatHash || chatHash !== activeChatHash) return null
      const reservation = { chatHash, revision }
      chatHash = null
      return reservation
    },
    restore(reservation: ComposerPlanReservation | null, activeChatHash: string): boolean {
      if (
        !reservation
        || activeChatHash !== reservation.chatHash
        || chatHash !== null
        || revision !== reservation.revision
      ) return false
      revision += 1
      chatHash = reservation.chatHash
      return true
    },
    setChatHash(nextChatHash: string | null): void {
      revision += 1
      chatHash = nextChatHash
    },
  }
}

/** Classify one composer submission against the exact active child chat, then consume Plan. */
export function createComposerRoomMessageEnvelope({
  activeChatHash,
  attachments,
  planChatHash,
  text,
}: {
  activeChatHash: string
  attachments: RoomAttachment[]
  planChatHash: string | null
  text: string
}): ComposerRoomMessageEnvelope {
  const asPlan = Boolean(activeChatHash && planChatHash === activeChatHash)
  return {
    input: {
      attachments,
      text,
      msgType: asPlan ? 'plan' : 'chat',
      metadata: asPlan
        ? { card: 'plan', kind: 'plan', is_plan: true }
        : undefined,
    },
  }
}

const RASTER_EXTS = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'])

function extOf(filename: string | undefined): string {
  if (!filename) return ''
  const i = filename.lastIndexOf('.')
  return i >= 0 ? filename.slice(i).toLowerCase() : ''
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** Normalize unknown message attachment payloads into RoomAttachment[]. */
export function normalizeRoomAttachments(raw: unknown): RoomAttachment[] {
  if (!Array.isArray(raw)) return []
  const out: RoomAttachment[] = []
  for (const item of raw) {
    if (!isObject(item)) continue
    const url = typeof item.url === 'string' ? item.url.trim() : ''
    if (!url) continue
    const name =
      typeof item.name === 'string'
        ? item.name
        : typeof item.filename === 'string'
          ? item.filename
          : undefined
    const mediaType =
      typeof item.mediaType === 'string'
        ? item.mediaType
        : typeof item.content_type === 'string'
          ? item.content_type
          : typeof item.type === 'string' && item.type.includes('/')
            ? item.type
            : undefined
    out.push({
      name,
      url,
      mediaType,
      storage: typeof item.storage === 'string' ? item.storage : undefined,
    })
  }
  return out
}

/** Map persisted room attachments → AI Elements AttachmentData for display. */
export function roomAttachmentsToAttachmentData(
  attachments: RoomAttachment[],
): AttachmentData[] {
  return attachments.map((a, i) => {
    const filename = a.name || a.url.split('/').pop() || `file-${i + 1}`
    const mediaType =
      a.mediaType ||
      (RASTER_EXTS.has(extOf(filename)) ? `image/${extOf(filename).slice(1)}` : 'application/octet-stream')
    return {
      id: nanoid(),
      type: 'file' as const,
      url: a.url,
      filename,
      mediaType: mediaType === 'image/jpg' ? 'image/jpeg' : mediaType,
    }
  })
}

async function dataUrlToFile(dataUrl: string, filename: string, mediaType?: string): Promise<File> {
  const res = await fetch(dataUrl)
  const blob = await res.blob()
  return new File([blob], filename || 'upload.bin', {
    type: mediaType || blob.type || 'application/octet-stream',
  })
}

/**
 * Upload composer FileUIPart list to POST /api/upload.
 * Returns room-ready attachment objects (url + name). Rejects SVG / unknown client types server-side.
 */
export async function uploadComposerFiles(
  files: FileUIPart[],
  isCurrent: () => boolean = () => true,
): Promise<RoomAttachment[]> {
  const { pdoFetch, PdoApiError } = await import('@/lib/pdo-api')
  const uploaded: RoomAttachment[] = []
  for (const part of files) {
    if (!isCurrent()) throw new PdoApiError('The chat changed before upload.', 409)
    const filename = part.filename || 'upload.bin'
    let file: File
    if (part.url?.startsWith('data:')) {
      file = await dataUrlToFile(part.url, filename, part.mediaType)
    } else if (part.url?.startsWith('blob:')) {
      const res = await fetch(part.url)
      const blob = await res.blob()
      file = new File([blob], filename, {
        type: part.mediaType || blob.type || 'application/octet-stream',
      })
    } else if (part.url && /^https?:\/\//i.test(part.url)) {
      // Already hosted — pass through without re-upload.
      uploaded.push({
        name: filename,
        url: part.url,
        mediaType: part.mediaType,
      })
      continue
    } else {
      throw new PdoApiError(`Cannot upload attachment without data/blob URL: ${filename}`, 400)
    }

    if (!isCurrent()) throw new PdoApiError('The chat changed before upload.', 409)
    const form = new FormData()
    form.append('file', file, filename)
    const response = await pdoFetch('/api/upload', {
      method: 'POST',
      body: form,
    })
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as { error?: string } | null
      throw new PdoApiError(body?.error || `upload failed (${response.status})`, response.status)
    }
    const body = (await response.json()) as UploadImageResponse
    if (!body.url) {
      throw new PdoApiError('upload response missing url', 500)
    }
    uploaded.push({
      name: body.name || filename,
      url: body.url,
      mediaType: part.mediaType || file.type,
      storage: body.storage,
    })
  }
  return uploaded
}

/** Capture eligibility before upload and recheck the same one-shot lifetime after it. */
export async function sendComposerAttachmentsOnce<T>(
  capture: () => T | null,
  upload: () => Promise<RoomAttachment[]>,
  send: (lifetime: T, attachments: RoomAttachment[]) => { sent: boolean; outcome?: 'unknown'; code?: string },
) {
  const lifetime = capture()
  if (!lifetime) return { sent: false, code: 'legacy_action_unavailable' }
  const attachments = await upload()
  return send(lifetime, attachments)
}

/** Detect plan-shaped room messages for AI Elements Plan rendering. */
export function isPlanMessage(message: {
  type?: string
  text?: string
  metadata?: Record<string, unknown>
  attachments?: unknown[]
}): boolean {
  const type = (message.type || '').toLowerCase()
  if (type === 'plan' || type === 'plan_card' || type === 'show_plan') return true

  const meta = message.metadata
  if (meta) {
    const card = String(meta.card || meta.kind || meta.message_kind || '').toLowerCase()
    if (card === 'plan' || card === 'plan_card' || card === 'show_plan') return true
    if (meta.plan && typeof meta.plan === 'object') return true
    if (meta.is_plan === true) return true
  }

  const text = message.text || ''
  // Explicit fence or heading conventions used in agent/plan handoffs
  if (/^```plan\b/im.test(text)) return true
  if (/^#+\s*(implementation\s+)?plan\b/im.test(text)) return true
  if (/^plan:\s+/im.test(text) && text.split('\n').length >= 3) return true

  const attachments = normalizeRoomAttachments(message.attachments)
  if (
    attachments.some((a) => {
      const n = (a.name || a.url || '').toLowerCase()
      return n.includes('plan') && (n.endsWith('.md') || n.endsWith('.mdx') || n.endsWith('.txt'))
    })
  ) {
    return true
  }

  return false
}

export function planTitleFromMessage(message: {
  text?: string
  metadata?: Record<string, unknown>
}): string {
  const meta = message.metadata
  if (meta) {
    if (typeof meta.title === 'string' && meta.title.trim()) return meta.title.trim()
    if (typeof meta.plan_title === 'string' && meta.plan_title.trim()) return meta.plan_title.trim()
    const plan = meta.plan
    if (isObject(plan) && typeof plan.title === 'string' && plan.title.trim()) {
      return plan.title.trim()
    }
  }
  return 'Plan'
}

export function planDescriptionFromMessage(message: {
  text?: string
  metadata?: Record<string, unknown>
}): string | undefined {
  const meta = message.metadata
  if (meta) {
    if (typeof meta.description === 'string' && meta.description.trim()) {
      return meta.description.trim().slice(0, 240)
    }
    const plan = meta.plan
    if (isObject(plan) && typeof plan.description === 'string' && plan.description.trim()) {
      return plan.description.trim().slice(0, 240)
    }
  }
  return undefined
}
