/** Authoritative v2 option projection. No client Cartesian products or readiness inference. */
export type ExecutionBinding = { provider: string; connection_id: string; model: string; variant_id: string | null; harness_id: string }
export type ExecutionScope = { viewerId: string; organizationPublicId: string; projectPublicId: string }
type Filters = { provider?: string; harness_id?: string; limit?: number; cursor?: string }
export type PilotPresetId = 'codex' | 'glm'
export type ExecutionOptionsRequest = Filters & (
  | { purpose: 'create'; selectedBinding?: ExecutionBinding; setup_preset_id?: PilotPresetId; connection_id?: string }
  | { purpose: 'rebind'; agent_public_id: string }
)
type DiscoveryBase = { reason_code: string | null; revision: string | null }
type CommonOption = { option_id: string; execution_revision: string; label: string; selectable: boolean }
export type ExecutionOption = CommonOption & (
  | { kind: 'native'; binding: ExecutionBinding & { connection_kind: 'subscription' | 'api' | 'subscription_runtime' | 'gateway' | 'local_runtime' }
      readiness: { installed: boolean | null; authentication: 'authenticated' | 'login_required' | 'unknown' | 'not_applicable'; runnable: 'ready' | 'unavailable' | 'unknown'; tools: 'verified' | 'unsupported' | 'unverified'; reason_codes: string[] }
      model_discovery: DiscoveryBase & { source: 'cli' | 'api' | 'builtin' | 'none'; status: 'discovered' | 'default_only' | 'unavailable' | 'stale'; observed_at: string | null } }
  | { kind: 'provider'; binding: ExecutionBinding & { connection_kind: 'api' | 'subscription_runtime' | 'gateway' | 'local_runtime' | null }
      readiness: { installed: boolean | null; authentication: 'verified' | 'unknown' | 'unavailable'; runnable: 'verified' | 'unknown' | 'unavailable'; tools: 'unsupported' | 'unverified'; reason_codes: string[] }
      model_discovery: DiscoveryBase & { source: 'catalog'; status: 'cataloged' | 'unavailable'; observed_at: null }
      evidence: { connection_version: number | null; catalog_composition_revision: string | null; descriptor_revision: string | null; target_fingerprint: string | null; adapter_id: string | null; adapter_hash: string | null; runtime_revision: string | null; readiness_verification_public_id: string | null; purpose: 'agent.create' | 'agent.reconcile'; harness_id: string }
      legacy_harness_id?: string | null }
)
export type ExecutionOptionsPage = { execution_options_version: 2; purpose: 'create' | 'rebind'; catalog_revision: string; execution_options: ExecutionOption[]; selected_option: ExecutionOption | null; page: { limit: number; complete: boolean; next_cursor: string | null } }
export type ExecutionSelectionDraft = { executionOptionId: string; expectedExecutionRevision: string; provider: string; connectionId: string; model: string; variantId: string; harnessId: string }
export type ExecutionSelection = ExecutionBinding & { execution_option_id: string; expected_execution_revision: string }

export function executionBindingKey(binding: ExecutionBinding): string {
  return JSON.stringify([binding.provider,binding.connection_id,binding.model,binding.variant_id,binding.harness_id])
}
export function draftExecutionBinding(draft: ExecutionSelectionDraft): ExecutionBinding {
  return { provider:draft.provider,connection_id:draft.connectionId,model:draft.model,variant_id:draft.variantId || null,harness_id:draft.harnessId }
}
export function completeExecutionBinding(binding: ExecutionBinding): boolean {
  return [binding.provider,binding.connection_id,binding.model,binding.harness_id].every(x=>typeof x==='string' && Boolean(x.trim())) && (binding.variant_id===null || (typeof binding.variant_id==='string' && Boolean(binding.variant_id.trim())))
}
export function executionOptionsKey(scope: ExecutionScope,request: ExecutionOptionsRequest) {
  const base = ['agent-execution-options-v2',scope.viewerId,scope.organizationPublicId,scope.projectPublicId,request.purpose,request.purpose==='rebind'?request.agent_public_id:'',request.provider??'',request.harness_id??'',request.purpose==='create'&&request.selectedBinding?executionBindingKey(request.selectedBinding):''] as const
  return request.purpose === 'create' && request.setup_preset_id
    ? [...base, request.setup_preset_id, request.connection_id ?? ''] as const
    : base
}
export function executionOptionsSearch(request: ExecutionOptionsRequest): URLSearchParams {
  const limit=request.limit??100
  if(!Number.isInteger(limit)||limit<1||limit>200)throw new Error('Invalid execution option page size.')
  const query=new URLSearchParams({purpose:request.purpose,limit:String(limit)})
  if(request.provider)query.set('provider',request.provider)
  if(request.harness_id)query.set('harness_id',request.harness_id)
  if(request.cursor)query.set('cursor',request.cursor)
  if(request.purpose==='rebind') {
    if(!request.agent_public_id.trim())throw new Error('An agent is required for rebind options.')
    query.set('agent_public_id',request.agent_public_id)
  } else {
    if (request.setup_preset_id) query.set('setup_preset_id', request.setup_preset_id)
    if (request.connection_id) {
      if (!request.setup_preset_id) throw new Error('A preset is required for the connection filter.')
      query.set('connection_id', request.connection_id)
    }
    if (request.selectedBinding) {
      if (!completeExecutionBinding(request.selectedBinding)) throw new Error('The selected execution binding is incomplete.')
      const b = request.selectedBinding
      for (const key of ['provider','connection_id','model','harness_id'] as const) query.set(`selected_${key}`, b[key])
      if (b.variant_id !== null) query.set('selected_variant_id', b.variant_id)
    }
  }
  return query
}
function canonical(value: unknown): string {
  if(value===null||typeof value!=='object')return JSON.stringify(value)
  if(Array.isArray(value))return `[${value.map(canonical).join(',')}]`
  return `{${Object.keys(value).sort().map(k=>`${JSON.stringify(k)}:${canonical((value as Record<string,unknown>)[k])}`).join(',')}}`
}
function validateRow(row: ExecutionOption) {
  if(!row || !['native','provider'].includes(row.kind) || !row.option_id || !/^sha256:[0-9a-f]{64}$/.test(row.execution_revision) || typeof row.selectable!=='boolean' || !completeExecutionBinding(row.binding)) throw new Error('Invalid execution option row. Retry options.')
}
export function collectExecutionOptionPage(previous: ExecutionOptionsPage | null,page: ExecutionOptionsPage): ExecutionOptionsPage {
  if(page.execution_options_version!==2 || !['create','rebind'].includes(page.purpose) || !/^sha256:[0-9a-f]{64}$/.test(page.catalog_revision) || !Array.isArray(page.execution_options) || !Number.isInteger(page.page?.limit) || page.page.limit<1 || page.page.limit>200 || typeof page.page.complete!=='boolean' || (page.page.complete ? page.page.next_cursor!==null : !page.page.next_cursor))throw new Error('Contradictory execution option page. Retry options.')
  if(previous && (previous.page.complete || previous.catalog_revision!==page.catalog_revision || previous.purpose!==page.purpose))throw new Error('Mixed or completed execution option snapshot. Retry options.')
  const rows=[...(previous?.execution_options??[])];const ids=new Set(rows.map(row=>row.option_id))
  for(const row of page.execution_options){validateRow(row);if(ids.has(row.option_id))throw new Error('Duplicate execution option ID. Retry options.');ids.add(row.option_id);rows.push(row)}
  const selected=page.selected_option??previous?.selected_option??null
  if(selected)validateRow(selected)
  if(previous && canonical(previous.selected_option)!==canonical(page.selected_option))throw new Error('Contradictory selected execution option. Retry options.')
  if(selected){const listed=rows.find(row=>row.option_id===selected.option_id);if(listed && canonical(listed)!==canonical(selected))throw new Error('Contradictory selected execution option. Retry options.')}
  return {...page,execution_options:rows,selected_option:selected,page:{...page.page}}
}
/** One entire snapshot is returned. A partial or aborted response never replaces a query. */
export async function loadExecutionOptionPages(fetchPage:(cursor?:string)=>Promise<ExecutionOptionsPage>,signal?:AbortSignal):Promise<ExecutionOptionsPage> {
  for(let attempt=0;attempt<2;attempt++) {
    let snapshot:ExecutionOptionsPage|null=null;let cursor:string|undefined;const seen=new Set<string>()
    try {
      while(true){signal?.throwIfAborted();const page=await fetchPage(cursor);signal?.throwIfAborted();snapshot=collectExecutionOptionPage(snapshot,page);if(snapshot.page.complete)return snapshot
        const next=snapshot.page.next_cursor!;if(seen.has(next))throw new Error('Execution option cursor loop. Retry options.');seen.add(next);cursor=next}
    } catch(error) {
      if(signal?.aborted)signal.throwIfAborted()
      const conflict=error as {status?:number;code?:string}
      if(attempt===0 && conflict.status===409 && conflict.code==='execution_options.snapshot_changed')continue
      throw error
    }
  }
  throw new Error('Execution options changed. Retry options.')
}
export function executionOptionRows(snapshot:ExecutionOptionsPage|undefined):ExecutionOption[] {
  if(!snapshot)return []
  const rows=[...snapshot.execution_options]
  if(snapshot.selected_option&&!rows.some(row=>row.option_id===snapshot.selected_option!.option_id))rows.push(snapshot.selected_option)
  return rows
}
export function selectExecutionOption<T extends ExecutionSelectionDraft>(draft:T,row:ExecutionOption):T {
  return {...draft,executionOptionId:row.option_id,expectedExecutionRevision:row.execution_revision,provider:row.binding.provider,connectionId:row.binding.connection_id,model:row.binding.model,variantId:row.binding.variant_id??'',harnessId:row.binding.harness_id}
}
export function executionSelectionForSubmit(draft:ExecutionSelectionDraft,snapshot:ExecutionOptionsPage|undefined|null):{ok:true;binding:ExecutionSelection}|{ok:false;reason:'options_incomplete'|'selection_required'|'selection_unavailable'|'selection_changed'} {
  if(!snapshot?.page.complete)return {ok:false,reason:'options_incomplete'}
  if(!draft.executionOptionId||!draft.expectedExecutionRevision)return {ok:false,reason:'selection_required'}
  const row=executionOptionRows(snapshot).find(row=>row.option_id===draft.executionOptionId)
  if(!row||!row.selectable)return {ok:false,reason:'selection_unavailable'}
  if(row.execution_revision!==draft.expectedExecutionRevision||executionBindingKey(row.binding)!==executionBindingKey(draftExecutionBinding(draft)))return {ok:false,reason:'selection_changed'}
  return {ok:true,binding:{provider:row.binding.provider,connection_id:row.binding.connection_id,model:row.binding.model,variant_id:row.binding.variant_id,harness_id:row.binding.harness_id,execution_option_id:row.option_id,expected_execution_revision:row.execution_revision}}
}
export function executionReadinessText(row:ExecutionOption):string {
  const model=row.model_discovery.status==='default_only'?'Configured default; concrete model not discovered.':`Model discovery: ${row.model_discovery.status}.`
  return `${model} Authentication: ${row.readiness.authentication}; execution: ${row.readiness.runnable}; tools: ${row.readiness.tools}.${row.readiness.reason_codes.length?' '+row.readiness.reason_codes.join(', '):''}`
}
