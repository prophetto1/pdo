import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  collectExecutionOptionPage, executionBindingKey, executionOptionsKey,
  executionOptionsSearch, executionSelectionForSubmit, loadExecutionOptionPages,
  selectExecutionOption, type ExecutionOption, type ExecutionOptionsPage,
} from './agent-execution-option-state.ts'

const rev = (n = 'a') => `sha256:${n.repeat(64)}`
const native: ExecutionOption = { kind: 'native', option_id: 'native.openai.codex-default', execution_revision: rev(), label: 'Codex configured default', selectable: true,
  binding: { provider: 'openai', connection_id: 'openai-subscription', connection_kind: 'subscription', model: 'native-default', variant_id: null, harness_id: 'codex-native' },
  readiness: { installed: true, authentication: 'unknown', runnable: 'unknown', tools: 'unverified', reason_codes: [] },
  model_discovery: { source: 'builtin', status: 'default_only', observed_at: null, reason_code: null, revision: null } }
const provider = (id = 'b', connection = 'api-one', variant: string | null = null): ExecutionOption => ({ kind: 'provider', option_id: `provider.${id.repeat(64)}`, execution_revision: rev(id), label: `API ${connection} ${variant ?? 'default'}`, selectable: true,
  binding: { provider: 'openai', connection_id: connection, connection_kind: 'api', model: 'model-a', variant_id: variant, harness_id: 'direct' },
  readiness: { installed: null, authentication: 'verified', runnable: 'verified', tools: 'unsupported', reason_codes: [] },
  model_discovery: { source: 'catalog', status: 'cataloged', observed_at: null, reason_code: null, revision: null },
  evidence: { connection_version: 1, catalog_composition_revision: null, descriptor_revision: null, target_fingerprint: null, adapter_id: null, adapter_hash: null, runtime_revision: null, readiness_verification_public_id: null, purpose: 'agent.create', harness_id: 'direct' } })
const page = (rows: ExecutionOption[] = [native], cursor: string | null = null, selected: ExecutionOption | null = null): ExecutionOptionsPage => ({ execution_options_version: 2, purpose: 'create', catalog_revision: rev(), execution_options: rows, selected_option: selected, page: { limit: 100, complete: cursor === null, next_cursor: cursor } })
const draft = { executionOptionId: '', expectedExecutionRevision: '', provider: '', connectionId: '', model: '', variantId: '', harnessId: '', label: 'Keep this', instruction: 'Do not discard' }

test('binding and query keys include all ownership, purpose, filters and variant dimensions', () => {
  const b = { provider: 'openai', connection_id: 'one', model: 'm', variant_id: null, harness_id: 'direct' }
  assert.equal(executionBindingKey(b), JSON.stringify(['openai','one','m',null,'direct']))
  assert.notEqual(executionBindingKey(b), executionBindingKey({ ...b, connection_id: 'two' }))
  assert.notEqual(executionBindingKey(b), executionBindingKey({ ...b, variant_id: 'fast' }))
  const scope = { viewerId: 'u', organizationPublicId: 'o', projectPublicId: 'p' }
  const key = executionOptionsKey(scope, { purpose: 'create', selectedBinding: b })
  for (const field of Object.keys(scope) as (keyof typeof scope)[]) assert.notDeepEqual(key, executionOptionsKey({ ...scope, [field]: 'other' }, { purpose: 'create', selectedBinding: b }))
  assert.notDeepEqual(key, executionOptionsKey(scope, { purpose: 'rebind', agent_public_id: 'a' }))
  assert.notDeepEqual(key, executionOptionsKey(scope, { purpose: 'create', provider: 'filter', selectedBinding: b }))
})
test('query serializer sends complete create tuple and no selected tuple on rebind', () => {
  const query = executionOptionsSearch({ purpose: 'create', selectedBinding: native.binding, cursor: 'opaque +/?', limit: 200 })
  assert.equal(query.get('selected_harness_id'), 'codex-native'); assert.equal(query.has('selected_variant_id'), false)
  assert.equal(query.get('cursor'), 'opaque +/?'); assert.equal(query.has('agent_public_id'), false)
  const rebind = executionOptionsSearch({ purpose: 'rebind', agent_public_id: 'agent-a' })
  assert.deepEqual([...rebind.keys()].sort(), ['agent_public_id','limit','purpose'])
  assert.throws(() => executionOptionsSearch({ purpose: 'create', selectedBinding: { ...native.binding, model: '' } }))
})
test('native unknown readiness is preserved, canonical harness retained and only binding plus pair serialized', () => {
  const selected = selectExecutionOption(draft, native); const snapshot = collectExecutionOptionPage(null, page())
  assert.equal(selected.harnessId, 'codex-native'); assert.equal(selected.instruction, draft.instruction)
  assert.equal(snapshot.execution_options[0].readiness.runnable, 'unknown')
  assert.deepEqual(executionSelectionForSubmit(selected, snapshot), { ok: true, binding: { provider: 'openai', connection_id: 'openai-subscription', model: 'native-default', variant_id: null, harness_id: 'codex-native', execution_option_id: native.option_id, expected_execution_revision: rev() } })
})
test('provider connections and variants remain distinct server rows', () => {
  const rows = [provider(), provider('c','api-two'), provider('d','api-two','fast')]
  const snapshot = collectExecutionOptionPage(null, page(rows))
  for (const row of rows) { const result = executionSelectionForSubmit(selectExecutionOption(draft,row),snapshot); assert.ok(result.ok); assert.equal(result.binding.connection_id,row.binding.connection_id); assert.equal(result.binding.variant_id,row.binding.variant_id) }
})
test('off-page selected option is retained independently, including unavailable rows', () => {
  const selected = { ...native, selectable: false }; const snapshot = collectExecutionOptionPage(null,page([provider()],null,selected))
  assert.equal(snapshot.selected_option?.option_id,native.option_id)
  assert.deepEqual(executionSelectionForSubmit(selectExecutionOption(draft,native),snapshot),{ok:false,reason:'selection_unavailable'})
  assert.equal(selectExecutionOption(draft,native).label,'Keep this')
})
test('incomplete, disappeared and changed revision selections never silently fall back', () => {
  const selected = selectExecutionOption(draft,native)
  assert.deepEqual(executionSelectionForSubmit(selected,collectExecutionOptionPage(null,page([native],'next'))),{ok:false,reason:'options_incomplete'})
  assert.deepEqual(executionSelectionForSubmit(selected,collectExecutionOptionPage(null,page([provider()]))),{ok:false,reason:'selection_unavailable'})
  const changed = { ...native, execution_revision:rev('c') };const snapshot=collectExecutionOptionPage(null,page([changed]))
  assert.deepEqual(executionSelectionForSubmit(selected,snapshot),{ok:false,reason:'selection_changed'})
  assert.ok(executionSelectionForSubmit(selectExecutionOption(selected,changed),snapshot).ok)
  assert.equal(selected.expectedExecutionRevision,rev())
})
test('duplicate IDs, contradictory selected rows, mixed catalogs and page contradictions fail closed', () => {
  assert.throws(()=>collectExecutionOptionPage(null,page([native,native])))
  assert.throws(()=>collectExecutionOptionPage(null,page([native],null,{...native,execution_revision:rev('b')})))
  const first=collectExecutionOptionPage(null,page([native],'next'))
  assert.throws(()=>collectExecutionOptionPage(first,{...page([provider()]),catalog_revision:rev('b')}))
  assert.throws(()=>collectExecutionOptionPage(first,page([native])))
  assert.throws(()=>collectExecutionOptionPage(first,page([provider()],null,native)))
  assert.throws(()=>collectExecutionOptionPage(collectExecutionOptionPage(null,page([native],'next',native)),page([provider()])))
  assert.throws(()=>collectExecutionOptionPage(null,{...page(),page:{limit:100,complete:false,next_cursor:null}}))
  assert.throws(()=>collectExecutionOptionPage(null,{...page(),page:{limit:100,complete:true,next_cursor:'next'}}))
})
test('loader completes every page and retains selection; opaque cursor loops fail', async () => {
  const calls:(string|undefined)[]=[]
  const snapshot=await loadExecutionOptionPages(async(cursor)=>{calls.push(cursor);return cursor ? page([provider()],null,native) : page([native],'two',native)})
  assert.deepEqual(calls,[undefined,'two']);assert.equal(snapshot.execution_options.length,2)
  await assert.rejects(loadExecutionOptionPages(async(cursor)=>cursor ? page([provider()],'two') : page([native],'two')), /cursor/)
})
test('snapshot conflict restarts once from beginning and repeated churn is retryable', async () => {
  let calls=0;const cursors:(string|undefined)[]=[]
  const snapshot=await loadExecutionOptionPages(async(cursor)=>{cursors.push(cursor);calls++;if(calls===2)throw Object.assign(new Error('changed'),{status:409,code:'execution_options.snapshot_changed'});return cursor?page([provider()]):page([native],'two')})
  assert.deepEqual(cursors,[undefined,'two',undefined,'two']);assert.equal(snapshot.execution_options.length,2)
  let attempts=0
  await assert.rejects(loadExecutionOptionPages(async()=>{attempts++;throw Object.assign(new Error('changed'),{status:409,code:'execution_options.snapshot_changed'})}),/changed/)
  assert.equal(attempts,2)
})
test('late response after abort cannot become the completed current snapshot', async () => {
  const controller=new AbortController()
  await assert.rejects(loadExecutionOptionPages(async()=>{controller.abort();return page()},controller.signal),{name:'AbortError'})
})
