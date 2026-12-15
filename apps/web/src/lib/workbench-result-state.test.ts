import test from 'node:test'
import assert from 'node:assert/strict'
import { applyInspectionReceipt, fileMatchesReference, makeInspectionRequest, matchesResultSource, mergeWorkbenchResult,
  parseFileInspectionReceipt, parseInspectionCapability, parseWorkbenchResultEvent, parseWorkbenchToolFrame,
  reconcileInspection, reconcileInspectionResults, reduceResultAttention, retainResultWindow, toolErrorMessages, workbenchResultKey } from './workbench-result-state.ts'
import { initialWorkbenchView } from './workbench-view-state.ts'

const id = (n: number) => '00000000-0000-4000-8000-' + String(n).padStart(12,'0')
const origin = { organization_public_id: 'org', project_public_id: 'project', session_hash: 'session', chat_hash: 'main' }
const scope = { userId: 'viewer', organizationPublicId: 'org', projectPublicId: 'project', sessionHash: 'session', chatHash: 'main' }
const identity = { ...origin, source_message_id: 0, source_message_uid: id(1), agent_public_id: 'agent-a',
  runtime_session_id: 'rt_' + 'a'.repeat(32), delivery_id: id(2), run_id: 'delivery:' + id(2), tool_call_id: id(3) }
const issued = { ...identity, type: 'tool.inspect_file.accepted', request_id: id(4), status: 'queued' }
const wire = { ...identity, schema_version: 'pdo.tool-result-event.v1', event_id: id(8), inspection_request_id: id(4),
  sequence: 4, tool_name: 'workspace_read_file', status: 'completed', occurred_at: '2026-02-28T22:00:00.123456Z',
  resource: {kind: 'file_ref', repository_public_id: 'repo', repository_attachment_public_id: 'attachment', path: 'README.md', revision: 'a'.repeat(64), size: 52}, error: null }
const ctx = { scopeReady: true, scope, snapshotRequestId: id(9) }
const envelope = (w: unknown) => ({ type: 'tool.event', data: w })
const failure = (code: keyof typeof toolErrorMessages, retryable = false) => ({ code, message: toolErrorMessages[code], retryable })
const current = parseWorkbenchResultEvent(wire)!
const snapshot = { type:'tool.snapshot', ...origin, request_id:id(9), events:[wire], complete: false, next_cursor: 'next.page' }
const input = { recipient_agent_public_id:'agent-a', resource:{kind:'file_ref' as const, repository_public_id:'repo',
  repository_attachment_public_id:'attachment',path:'README.md',expected_revision:'a'.repeat(64)} }

test('strict wire maps zero sequence, UTC microseconds and the exact authorized reference', () => {
  assert.ok(current); assert.equal(current.sourceMessageSequence,0); assert.equal(current.sourceMessageUid,id(1))
  assert.equal(current.inspectionRequestId,id(4)); assert.equal(current.runtimeSessionId,identity.runtime_session_id)
  assert.equal(fileMatchesReference(current.resource!,wire.resource),true)
  assert.equal(fileMatchesReference(current.resource!,{...wire.resource,repository_attachment_public_id:'other'}),false)
  for (const patch of [{status:'awaiting_input'}, {sequence:7}, {sequence:1}, {source_message_id:true}, {unexpected:1},
    {run_id:'other'}, {resource:null}, {occurred_at:'2026-02-29T22:00:00Z'}, {source_message_uid:'legacy'}, {sequence:3},
    {resource:{...wire.resource,path:'../README.md'}}, {resource:{...wire.resource,size:524_289}},
    {status:'failed',resource:null,error:{...failure('tool.read_failed'),message:'arbitrary message'}},
    {status:'failed',resource:null,error:failure('tool.operator_required')}, {status:'cancelled',resource:null,error:failure('tool.authorization_expired')}]) {
    assert.equal(parseWorkbenchResultEvent({...wire,...patch}),null,JSON.stringify(patch))
  }
  assert.ok(parseWorkbenchResultEvent({...wire,status:'cancelled',sequence:2,resource:null,error:failure('tool.cancelled')}))
})
test('socket-only frames require acknowledged current origin and a correlated scoped snapshot', () => {
  assert.deepEqual(parseWorkbenchToolFrame(envelope(wire),ctx)?.events,[current])
  for (const frame of [{type:'history_batch',messages:[wire]}, {type:'message',data:{metadata:wire}},issued,
    envelope({...wire,chat_hash:'other'}),{...envelope(wire),client:true},{...snapshot,events:[wire,wire]},
    {...snapshot,events:[{...wire,project_public_id:'other'}]}, {...snapshot,request_id:id(10)}, {...snapshot,next_cursor:null},
    {...snapshot,events:Array(51).fill(wire)}]) assert.equal(parseWorkbenchToolFrame(frame,ctx),null)
  assert.equal(parseWorkbenchToolFrame(envelope(wire),{...ctx,scopeReady:false}),null)
  assert.deepEqual(parseWorkbenchToolFrame(snapshot,ctx),{replay:true,events:[current],nextCursor:'next.page',error:null})
  assert.deepEqual(parseWorkbenchToolFrame({...snapshot,events:[],complete:true,next_cursor:null},ctx)?.events,[])
  assert.equal(parseWorkbenchToolFrame({type:'tool.snapshot.rejected',...origin,request_id:id(9),error:failure('tool.resource_denied')},ctx)?.error?.code,'tool.resource_denied')
})
test('links only a canonical typed source at the exact origin, public UID and sequence', () => {
  const message = {id:0,uid:id(1),type:'message',sender:'user'}
  assert.ok(matchesResultSource(current,message,scope))
  for (const patch of [{id:1},{uid:id(3)},{type:'chat'},{sender:'system'}]) assert.equal(matchesResultSource(current,{...message,...patch},scope),false)
  assert.equal(matchesResultSource(current,message,{...scope,sessionHash:'another'}),false)
})
test('a replay cannot regress or resurrect a result and conflicting identities fail closed', () => {
  const queued = parseWorkbenchResultEvent({...wire,event_id:id(5),sequence:1,status:'queued',resource:null})!
  const key = workbenchResultKey(current)
  const latest = mergeWorkbenchResult(mergeWorkbenchResult({},queued,false),current,false)
  assert.equal(mergeWorkbenchResult(latest,queued,true),latest)
  assert.equal(mergeWorkbenchResult(latest,current,true),latest)
  assert.ok(mergeWorkbenchResult(latest,{...current,occurredAt:'2026-02-27T22:00:00Z'},true)[key].conflict)
  assert.ok(mergeWorkbenchResult(latest,{...queued,eventId:id(6),sourceMessageUid:id(12)},true)[key].conflict)
  const duplicateUid = mergeWorkbenchResult(latest,{...current,inspectionRequestId:id(23),deliveryId:id(22),runId:'delivery:'+id(22),toolCallId:id(24)},false)
  assert.ok(duplicateUid[key].conflict)
  const outOfOrder = mergeWorkbenchResult(mergeWorkbenchResult({},current,true),queued,false)
  assert.equal(outOfOrder[key].event,current); assert.equal(outOfOrder[key].replay,true)
  const item = outOfOrder[key]
  const limited = retainResultWindow({pinned:item,older:item,active:{...item,event:queued},newer:item},['pinned'],3)
  assert.deepEqual(Object.keys(limited),['pinned','active','newer'])
})
test('accepted, unknown, rejected and canonical lookup keep different meanings and one stable request', () => {
  const request = makeInspectionRequest(input,'general',id(4))!
  const entry = {request,state:'pending' as const,uncertain:false}
  assert.deepEqual(Object.keys(request).sort(),['channel','recipient_agent_public_id','request_id','resource','type'])
  const ack = parseFileInspectionReceipt(issued,scope,id(4))!
  assert.equal(applyInspectionReceipt(entry,ack).state,'accepted')
  assert.equal(parseFileInspectionReceipt({...issued,project_public_id:'other'},scope,id(4)),null)
  assert.equal(parseFileInspectionReceipt(issued,scope,id(6)),null)
  const unsure = {...origin,type:'tool.inspect_file.unknown',request_id:id(4),error:failure('tool.commit_unknown',true)}
  const unknown = applyInspectionReceipt(entry,parseFileInspectionReceipt(unsure,scope,id(4))!)
  assert.equal(unknown.state,'unknown')
  const rejection = parseFileInspectionReceipt({...unsure,type:'tool.inspect_file.rejected',error:failure('tool.disabled')},scope,id(4))!
  assert.equal(applyInspectionReceipt(unknown,rejection).state,'unknown')
  assert.equal(applyInspectionReceipt(entry,rejection).state,'rejected')
  assert.equal(reconcileInspection(unknown,current),unknown)
  const own = applyInspectionReceipt(unknown,ack)
  assert.equal(reconcileInspection(own,current).state,'accepted')
  const other = { ...current, eventId:id(32), deliveryId:id(30), runId:'delivery:'+id(30), toolCallId:id(31) }
  const both = mergeWorkbenchResult(mergeWorkbenchResult({}, current, true), other, true)
  assert.equal(Object.keys(both).length,2)
  assert.ok(Object.values(both).every(result => !result.conflict))
  assert.equal(reconcileInspection(unknown,other),unknown); assert.equal(reconcileInspection(own,other),own)
  assert.equal(reconcileInspection(unknown,{...current,agentPublicId:'other'}),unknown)
})
test('attention follows only an explicit current run and protects pinned, dirty, hidden and replay state', () => {
  const view = {...initialWorkbenchView(),followRunId:current.runId}
  const context = {scope,dirty:false,visible:true,replay:false,acceptedSequence:0}
  const key=workbenchResultKey(current)
  assert.equal(reduceResultAttention(view,current,context).selectedResultKey,key)
  for(const changes of [{dirty:true},{visible:false}]) {
    const next=reduceResultAttention(view,current,{...context,...changes}); assert.equal(next.selectedResultKey,null); assert.deepEqual(next.pendingResultKeys,[key])
  }
  assert.deepEqual(reduceResultAttention({...view,pinnedResultKey:'other'},current,context).pendingResultKeys,[key])
  assert.equal(reduceResultAttention(view,current,{...context,replay:true}),view)
  assert.equal(reduceResultAttention(view,current,{...context,acceptedSequence:4}),view)
  assert.equal(reduceResultAttention(view,{...current,chatHash:'other'},context),view)
})
test('capability independently allows lookup after admission closes, scoped to main', () => {
  const cap = {schema_version:'pdo.file-tool-capability.v1',request_supported:false,lookup_supported:true,
    snapshot_supported:true,cancel_supported:false,event_schema:'pdo.tool-result-event.v1',scope_kind:'main',
    child_supported:false,tool_name:'workspace_read_file',reason:'tool.disabled',max_snapshot_limit:50}
  assert.ok(parseInspectionCapability(cap)); assert.equal(parseInspectionCapability({...cap,scope_kind:'child'}),null)
  assert.equal(parseInspectionCapability({...cap,child_supported:true}),null); assert.equal(parseInspectionCapability({...cap,max_snapshot_limit:500}),null)
})

test('the sender receipt binds source, runtime, request and file identity in either arrival order', () => {
  const request = makeInspectionRequest(input, 'general', id(4))!
  const receipt = parseFileInspectionReceipt(issued, scope, request.request_id)!
  const local = applyInspectionReceipt({ request, state: 'pending', uncertain: false }, receipt)
  const key = workbenchResultKey(current)
  for (const mismatch of [
    { sourceMessageSequence: 2 }, { sourceMessageUid: id(33) }, { runtimeSessionId: 'rt_' + '7'.repeat(32) },
    { inspectionRequestId: id(99) }, { agentPublicId: 'another' },
    { resource: { ...current.resource!, path: 'other.md' } },
  ]) {
    const results = mergeWorkbenchResult({}, { ...current, ...mismatch }, true)
    const bound = reconcileInspectionResults({ [request.request_id]: local }, results)
    assert.equal(bound.requests[request.request_id].state, 'conflict')
    assert.equal(bound.results[key].conflict, true)
  }
  const differentSource = parseFileInspectionReceipt({ ...issued, source_message_id: 3 }, scope, request.request_id)!
  assert.equal(applyInspectionReceipt(local, differentSource).state, 'conflict')
  assert.equal(reconcileInspectionResults({ [request.request_id]: local }, mergeWorkbenchResult({}, current, true)).requests[request.request_id], local)
})
