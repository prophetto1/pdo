import assert from 'node:assert/strict'
import { beforeEach, describe, it } from 'node:test'
import {
  beginSubmissionRetry, beginSubmissionStatus, createSubmissionRequest, isOneShotCommand,
  markSubmissionUnknown, ordinarySubmitAvailable, parseSubmissionCapability, reduceSubmissionFrame,
  submissionOrigin, submissionStatusLabel, type SubmissionEntry, type SubmissionReceipt,
} from './chat-submission-state.ts'
import { getSubmission, getSubmissionForRevision, reserveOrdinarySubmission, resetChatSubmissionStore } from '../stores/chat-submission-store.ts'

const scope = { userId: 'user-a', organizationPublicId: 'org-a', projectPublicId: 'project-a', sessionHash: 'parent-a', chatHash: 'main-a' }
const id = '00000000-0000-0000-0000-000000000001'
const query = '00000000-0000-0000-0000-000000000002'
const uid = '00000000-0000-0000-0000-000000000003'
const input = { text: 'hello', draftRevision: 1 }
const capability = { schema_version: 'pdo.message-submission-capability.v1', submission_schema: 'pdo.message-submission.v1', receipt_schema: 'pdo.message-receipt.v1', submit_supported: true, status_supported: true, child_supported: false, attachments_supported: false, scope_kind: 'main', delivery_mode: 'governed_main', msg_types: ['chat', 'plan'], reason: null }
function entry(): SubmissionEntry {
  const created = createSubmissionRequest(scope, id, input)
  assert.ok('request' in created)
  return { scope, request: created.request, draftRevision: 1, epoch: 1, state: 'pending', hadUncertainty: false, receipt: null, error: null, statusRequest: null }
}
function receipt(): SubmissionReceipt {
  return { type: 'message.submit.accepted', schema_version: 'pdo.message-receipt.v1', ...submissionOrigin(scope), submission_id: id, state: 'committed', source_message_id: 0, source_message_uid: uid, deliveries: [], committed_at: '2026-12-03T00:00:00Z' }
}
const context = { scope, epoch: 1 }
const rejection = () => ({ type: 'message.submit.rejected', schema_version: 'pdo.message-receipt.v1', ...submissionOrigin(scope), submission_id: id, committed: false, error: { code: 'message.submission_unavailable', message: 'message.submission_unavailable', retryable: true } })
beforeEach(resetChatSubmissionStore)

describe('authoritative capabilities and request boundary', () => {
  it('requires an exact current supported main capability', () => {
    assert.equal(ordinarySubmitAvailable(parseSubmissionCapability(capability)), true)
    for (const value of [null, {}, { ...capability, schema_version: 'v0' }, { ...capability, submit_supported: 'true' }, { ...capability, child_supported: true }, { ...capability, scope_kind: 'child' }, { ...capability, scope_kind: ['main'] }, { ...capability, delivery_mode: ['governed_main'] }]) {
      assert.equal(ordinarySubmitAvailable(parseSubmissionCapability(value)), false)
    }
    const disabled = parseSubmissionCapability({ ...capability, submit_supported: false, reason: 'rollout_disabled' })
    assert.equal(ordinarySubmitAvailable(disabled), false)
    assert.equal(disabled?.status_supported, true)
  })
  it('rejects attachments and commands without introducing a legacy payload', () => {
    for (const changes of [{ attachments: [{}] }, { text: '@worker /clear' }, { replyTo: true as unknown as number }, { text: '' }]) {
      assert.ok('code' in createSubmissionRequest(scope, id, { ...input, ...changes }))
    }
    assert.equal(isOneShotCommand('/tmp/readme'), false)
    assert.equal(isOneShotCommand('Please review /clear in this document'), false)
    const normalized = createSubmissionRequest(scope, id, { ...input, text: '  hello  ', msgType: 'plan' })
    assert.ok('request' in normalized)
    assert.equal(normalized.request.text, 'hello')
    assert.equal(normalized.request.msg_type, 'plan')
    assert.equal('sender' in normalized.request, false)
    assert.equal('metadata' in normalized.request, false)
    assert.equal('draftRevision' in normalized.request, false)
  })
})

describe('receipt and status correlation', () => {
  it('accepts sequence zero without confusing the public UID with the sequence', () => {
    const next = reduceSubmissionFrame(entry(), receipt(), context)
    assert.equal(next.state, 'confirmed')
    assert.equal(next.receipt?.source_message_id, 0)
    assert.equal(next.receipt?.source_message_uid, uid)
    assert.equal(submissionStatusLabel(next), 'Sent · saved to conversation')
  })
  it('ignores wrong account, every origin dimension, replaced socket and malformed receipts', () => {
    const previous = entry()
    assert.equal(reduceSubmissionFrame(previous, receipt(), { scope: { ...scope, userId: 'other' }, epoch: 1 }), previous)
    assert.equal(reduceSubmissionFrame(previous, receipt(), { scope, epoch: 2 }), previous)
    for (const key of Object.keys(submissionOrigin(scope))) assert.equal(reduceSubmissionFrame(previous, { ...receipt(), [key]: 'foreign' }, context), previous)
    for (const change of [{ schema_version: 'old' }, { submission_id: query }, { state: ['committed'] }, { state: ['deleted'] }, { source_message_id: uid }, { source_message_id: -1 }, { source_message_uid: null }, { deliveries: [{ agent_public_id: 'agent', delivery_id: null }] }, { committed_at: 'invalid' }]) {
      assert.equal(reduceSubmissionFrame(previous, { ...receipt(), ...change }, context), previous)
    }
  })
  it('requires matching outstanding status ID and a fully matching nested receipt', () => {
    const pending = beginSubmissionStatus(entry(), 1, query, false)
    const status = { type: 'message.submission.status', schema_version: 'pdo.message-receipt.v1', ...submissionOrigin(scope), submission_id: id, request_id: query, state: 'committed', receipt: receipt() }
    assert.equal(reduceSubmissionFrame(entry(), status, context).state, 'pending')
    assert.equal(reduceSubmissionFrame(pending, { ...status, request_id: uid }, context), pending)
    for (const bad of [{ ...receipt(), project_public_id: 'foreign' }, { ...receipt(), submission_id: query }, { ...receipt(), state: 'deleted' }]) {
      assert.equal(reduceSubmissionFrame(pending, { ...status, receipt: bad }, context), pending)
    }
    assert.equal(reduceSubmissionFrame(pending, status, context).state, 'confirmed')
  })
  it('never accepts history or metadata as a receipt', () => {
    const pending = entry()
    for (const frame of [{ type: 'message', data: { uid, metadata: { pdo_submission_v1: receipt() } } }, { type: 'history_batch', messages: [receipt()] }]) {
      assert.equal(reduceSubmissionFrame(pending, frame, context), pending)
    }
  })
  it('preserves unknown on failed status and a later retry rejection', () => {
    const pending = beginSubmissionStatus(markSubmissionUnknown(entry()), 1, query, true)
    const error = { type: 'message.submission.status.error', schema_version: 'pdo.message-receipt.v1', ...submissionOrigin(scope), submission_id: id, request_id: query, error: { code: 'message.persistence_unavailable', message: 'message.persistence_unavailable', retryable: true } }
    assert.equal(reduceSubmissionFrame(pending, { ...error, request_id: null }, context), pending)
    assert.equal(reduceSubmissionFrame(pending, { ...error, committed: false }, context), pending)
    const unknown = reduceSubmissionFrame(pending, error, context)
    assert.equal(unknown.state, 'unknown')
    assert.deepEqual(unknown.request, pending.request)
    const retry = beginSubmissionRetry(unknown, 1)
    assert.equal(reduceSubmissionFrame(retry, rejection(), context).state, 'unknown')
    assert.equal(reduceSubmissionFrame(entry(), rejection(), context).state, 'failed')
  })
  it('an unrelated close does not erase a first definitive rejection', () => {
    const failed = reduceSubmissionFrame(entry(), rejection(), context)
    assert.equal(markSubmissionUnknown(failed), failed)
    assert.equal(failed.hadUncertainty, false)
    assert.equal(markSubmissionUnknown(beginSubmissionRetry(failed, 2)).state, 'unknown')
  })
  it('not_found retains the original frozen ID and cannot erase a confirmation', () => {
    const pending = beginSubmissionStatus(markSubmissionUnknown(entry()), 1, query, true)
    const absent = { type: 'message.submission.status', schema_version: 'pdo.message-receipt.v1', ...submissionOrigin(scope), submission_id: id, request_id: query, state: 'not_found', receipt: null }
    const next = reduceSubmissionFrame(pending, absent, context)
    assert.equal(next.state, 'unknown')
    assert.equal(next.request.submission_id, id)
    const confirmed = beginSubmissionStatus(reduceSubmissionFrame(entry(), receipt(), context), 1, query, false)
    assert.equal(reduceSubmissionFrame(confirmed, absent, context), confirmed)
  })
  it('deleted and queued confirmations never describe an agent reply or completion', () => {
    const deleted = reduceSubmissionFrame(entry(), { ...receipt(), state: 'deleted' }, context)
    assert.equal(submissionStatusLabel(deleted), 'Sent and removed from the conversation.')
    const queued = reduceSubmissionFrame(entry(), { ...receipt(), deliveries: [{ agent_public_id: 'agent-a', delivery_id: query }] }, context)
    assert.equal(submissionStatusLabel(queued), 'Sent · queued for agents')
    assert.equal(reduceSubmissionFrame(deleted, receipt(), context), deleted)
  })
})

describe('one frozen submission per scoped revision', () => {
  it('double Send allocates one ID and returns the original body without another attempt', () => {
    let allocated = 0
    const allocate = () => { allocated++; return id }
    assert.equal(reserveOrdinarySubmission(scope, input, 1, allocate).kind, 'created')
    assert.equal(reserveOrdinarySubmission(scope, input, 1, allocate).kind, 'existing')
    assert.equal(allocated, 1)
    const conflict = reserveOrdinarySubmission(scope, { ...input, text: 'changed' }, 1, allocate)
    assert.deepEqual(conflict, { kind: 'invalid', code: 'message.draft_revision_conflict' })
  })
  it('isolates all five scope fields and protects frozen data from caller mutation', () => {
    reserveOrdinarySubmission(scope, input, 1, () => id)
    for (const key of Object.keys(scope)) assert.equal(getSubmission({ ...scope, [key]: 'other' }, id), null)
    const value = getSubmission(scope, id)!
    ;(value.scope as { userId: string }).userId = 'tampered'
    ;(value.request as { text: string }).text = 'tampered'
    assert.equal(getSubmissionForRevision(scope, 1)?.request.text, 'hello')
  })
})
