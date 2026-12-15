import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  isPlanMessage,
  normalizeRoomAttachments,
  planTitleFromMessage,
  roomAttachmentsToAttachmentData,
  createComposerPlanSelectionStore,
  sendComposerAttachmentsOnce,
} from './chat-attachments.ts'

describe('normalizeRoomAttachments', () => {
  it('keeps url + name objects', () => {
    const out = normalizeRoomAttachments([
      { url: '/uploads/abc.png', name: 'shot.png' },
      { url: '', name: 'bad' },
      null,
    ])
    assert.deepEqual(out, [{ url: '/uploads/abc.png', name: 'shot.png', mediaType: undefined, storage: undefined }])
  })
})

describe('roomAttachmentsToAttachmentData', () => {
  it('maps to AI Elements file parts', () => {
    const data = roomAttachmentsToAttachmentData([
      { url: '/uploads/x.png', name: 'x.png', mediaType: 'image/png' },
    ])
    assert.equal(data.length, 1)
    assert.equal(data[0].type, 'file')
    if (data[0].type === 'file') {
      assert.equal(data[0].url, '/uploads/x.png')
      assert.equal(data[0].filename, 'x.png')
      assert.equal(data[0].mediaType, 'image/png')
    }
    assert.ok(data[0].id)
  })
})

describe('isPlanMessage', () => {
  it('detects type and metadata', () => {
    assert.equal(isPlanMessage({ type: 'plan', text: 'hi' }), true)
    assert.equal(isPlanMessage({ type: 'chat', text: 'hi', metadata: { card: 'plan' } }), true)
    assert.equal(isPlanMessage({ type: 'chat', text: '# Implementation plan\n\n1. Do x' }), true)
    assert.equal(isPlanMessage({ type: 'chat', text: 'hello world' }), false)
  })

  it('detects plan-named attachments', () => {
    assert.equal(
      isPlanMessage({
        type: 'chat',
        text: 'see file',
        attachments: [{ url: '/uploads/a.md', name: 'remediation-plan.md' }],
      }),
      true,
    )
  })
})

describe('planTitleFromMessage', () => {
  it('does not duplicate a body heading as Plan chrome', () => {
    assert.equal(planTitleFromMessage({ text: '# Rollout plan\n\nSteps' }), 'Plan')
  })

  it('uses explicit title metadata when present', () => {
    assert.equal(
      planTitleFromMessage({
        metadata: { title: 'Rollout plan' },
        text: 'Steps',
      }),
      'Rollout plan',
    )
  })
})

describe('explicit one-shot attachments and Plan ownership', () => {
  it('denies unavailable actions before any upload', async () => {
    let uploaded = 0
    const result = await sendComposerAttachmentsOnce(() => null, async () => { uploaded++; return [] }, () => { throw new Error('must not send') })
    assert.equal(result.sent, false)
    assert.equal(uploaded, 0)
  })
  it('retains the captured lifetime after a delayed upload', async () => {
    const original = { epoch: 1 }
    let current = original
    const result = await sendComposerAttachmentsOnce(() => current, async () => { current = { epoch: 2 }; return [] }, lifetime => ({ sent: lifetime === current, code: 'legacy_action_unavailable' }))
    assert.equal(result.sent, false)
  })
  it('reports transport-only uncertainty and makes one send', async () => {
    let sent = 0
    const result = await sendComposerAttachmentsOnce(() => ({ epoch: 1 }), async () => [{ url: '/synthetic/file' }], (_lifetime, attachments) => {
      assert.equal(attachments.length, 1); sent++
      return { sent: true, outcome: 'unknown' }
    })
    assert.equal(sent, 1)
    assert.equal(result.outcome, 'unknown')
  })
  it('does not restore a reservation over a later explicit Plan choice', () => {
    const plan = createComposerPlanSelectionStore('main')
    const reservation = plan.reserve('main')
    assert.equal(plan.getChatHash(), null)
    plan.setChatHash('main')
    assert.equal(plan.restore(reservation, 'main'), false)
    assert.equal(plan.getChatHash(), 'main')
  })
})
