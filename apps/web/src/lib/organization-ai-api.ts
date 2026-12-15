import { pdoApiUrl, pdoJson } from '@/lib/pdo-api'

import type {
  CatalogPageResponse_CatalogTargetSummary_ as CatalogTargetPage,
  CatalogPageResponse_LlmModelDescriptor_ as LlmModelPage,
  CatalogPageResponse_ProviderSummaryView_ as ProviderCatalogPage,
  CatalogTargetPolicyUpdate,
  CatalogTargetPolicyView,
  CatalogTargetSummary,
  LlmModelDescriptor,
  LlmModelDetailView,
  LlmTarget,
  ProviderActionAccepted,
  ProviderConnectionActionCancel,
  ProviderConnectionActionCreate,
  ProviderConnectionCreate,
  ProviderConnectionDetail,
  ProviderConnectionPage,
  ProviderConnectionPatch,
  ProviderCredentialReplace,
  ProviderSummaryView,
  ProviderVerificationPage,
  ServiceRoleAssignmentUpdate,
  ServiceRoleAssignmentView,
  ServiceRoleItemView,
  ServiceRolePage,
  SttTarget,
  TtsTarget,
} from '../../../../packages/provider-catalog/generated/contracts/provider-api.v1.generated'

export type ProviderCapability = 'llm' | 'stt' | 'tts'
export type CatalogTarget = LlmTarget | SttTarget | TtsTarget
export type {
  CatalogTargetPolicyUpdate,
  CatalogTargetPolicyView,
  CatalogTargetSummary,
  LlmModelDescriptor,
  LlmModelDetailView,
  ProviderActionAccepted,
  ProviderConnectionActionCreate,
  ProviderConnectionCreate,
  ProviderConnectionDetail,
  ProviderConnectionPatch,
  ProviderCredentialReplace,
  ProviderSummaryView,
  ServiceRoleAssignmentUpdate,
  ServiceRoleAssignmentView,
  ServiceRoleItemView,
}

export type CatalogQuery = {
  capability?: ProviderCapability
  cursor?: string | null
  limit?: number
  providerId?: string | null
  query?: string | null
}

export type ConnectionQuery = Pick<CatalogQuery, 'capability' | 'cursor' | 'limit' | 'providerId'> & {
  includeDisabled?: boolean
}

export type ProviderActionEvent = {
  action_version: number
  created_at: string
  event_type: string
  payload: Readonly<Record<string, unknown>>
  sequence: number
}

function requiredSegment(value: string, label: string) {
  const normalized = value.trim()
  if (!normalized) throw new Error(`${label} is required.`)
  return encodeURIComponent(normalized)
}

function organizationPath(organizationPublicId: string) {
  return `/api/organizations/${requiredSegment(organizationPublicId, 'organizationPublicId')}`
}

function withQuery(path: string, values: Readonly<Record<string, string | number | boolean | null | undefined>>) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value === undefined || value === null || value === '') continue
    params.set(key, String(value))
  }
  const query = params.toString()
  return query ? `${path}?${query}` : path
}

function jsonBody(value: unknown): RequestInit {
  return { body: JSON.stringify(value) }
}

export function listProviderCatalog(
  organizationPublicId: string,
  query: Omit<CatalogQuery, 'providerId'> = {},
) {
  return pdoJson<ProviderCatalogPage>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-catalog/providers`,
    {
      capability: query.capability,
      cursor: query.cursor,
      limit: query.limit,
      query: query.query,
    },
  ))
}

export function listCatalogTargets(
  organizationPublicId: string,
  query: CatalogQuery & { capability: ProviderCapability },
  init: RequestInit = {},
) {
  return pdoJson<CatalogTargetPage>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-catalog/targets`,
    {
      capability: query.capability,
      cursor: query.cursor,
      limit: query.limit,
      provider_id: query.providerId,
      query: query.query,
    },
  ), init)
}

export function listLlmModels(
  organizationPublicId: string,
  query: Omit<CatalogQuery, 'capability'> & { providerId: string },
) {
  return pdoJson<LlmModelPage>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-catalog/llm-models`,
    {
      cursor: query.cursor,
      limit: query.limit,
      provider_id: query.providerId,
      query: query.query,
    },
  ))
}

export function getLlmModel(
  organizationPublicId: string,
  providerId: string,
  modelId: string,
) {
  return pdoJson<LlmModelDetailView>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-catalog/llm-model`,
    { model_id: modelId, provider_id: providerId },
  ))
}

export function listProviderConnections(
  organizationPublicId: string,
  query: ConnectionQuery = {},
) {
  return pdoJson<ProviderConnectionPage>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-connections`,
    {
      capability: query.capability,
      cursor: query.cursor,
      include_disabled: query.includeDisabled,
      limit: query.limit,
      provider_id: query.providerId,
    },
  ))
}

export function createProviderConnection(
  organizationPublicId: string,
  input: ProviderConnectionCreate,
) {
  return pdoJson<ProviderConnectionDetail>(
    `${organizationPath(organizationPublicId)}/provider-connections`,
    { ...jsonBody(input), method: 'POST' },
  )
}

export function getProviderConnection(organizationPublicId: string, publicId: string) {
  return pdoJson<ProviderConnectionDetail>(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}`,
  )
}

export function patchProviderConnection(
  organizationPublicId: string,
  publicId: string,
  input: ProviderConnectionPatch,
) {
  return pdoJson<ProviderConnectionDetail>(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}`,
    { ...jsonBody(input), method: 'PATCH' },
  )
}

export function replaceProviderCredential(
  organizationPublicId: string,
  publicId: string,
  input: ProviderCredentialReplace,
) {
  return pdoJson<ProviderConnectionDetail>(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}/credential`,
    { ...jsonBody(input), method: 'PUT' },
  )
}

export function revokeProviderCredential(
  organizationPublicId: string,
  publicId: string,
  expectedVersion: number,
) {
  return pdoJson<void>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}/credential`,
    { expected_version: expectedVersion },
  ), { method: 'DELETE' })
}

export function deleteProviderConnection(
  organizationPublicId: string,
  publicId: string,
  expectedVersion: number,
) {
  return pdoJson<void>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}`,
    { expected_version: expectedVersion },
  ), { method: 'DELETE' })
}

export function startProviderAction(
  organizationPublicId: string,
  publicId: string,
  input: ProviderConnectionActionCreate,
) {
  return pdoJson<ProviderActionAccepted>(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}/actions`,
    { ...jsonBody(input), method: 'POST' },
  )
}

export function cancelProviderAction(
  organizationPublicId: string,
  actionPublicId: string,
  input: ProviderConnectionActionCancel,
) {
  return pdoJson<ProviderActionAccepted>(
    `${organizationPath(organizationPublicId)}/provider-connection-actions/${requiredSegment(actionPublicId, 'actionPublicId')}/cancel`,
    { ...jsonBody(input), method: 'POST' },
  )
}

export function providerActionEventsUrl(
  organizationPublicId: string,
  actionPublicId: string,
  cursor = 0,
) {
  return pdoApiUrl(withQuery(
    `${organizationPath(organizationPublicId)}/provider-connection-actions/${requiredSegment(actionPublicId, 'actionPublicId')}/events`,
    { cursor },
  ))
}

export function subscribeToProviderAction(
  organizationPublicId: string,
  actionPublicId: string,
  handlers: {
    onError: () => void
    onEvent: (event: ProviderActionEvent) => void
  },
  cursor = 0,
) {
  const source = new EventSource(
    providerActionEventsUrl(organizationPublicId, actionPublicId, cursor),
    { withCredentials: true },
  )
  const receive = (event: MessageEvent<string>) => {
    try {
      handlers.onEvent(JSON.parse(event.data) as ProviderActionEvent)
    } catch {
      handlers.onError()
    }
  }
  for (const eventType of ['accepted', 'started', 'progress', 'awaiting_user', 'succeeded', 'failed', 'cancelled']) {
    source.addEventListener(eventType, receive as EventListener)
  }
  source.onerror = handlers.onError
  return () => source.close()
}

export function listProviderVerifications(
  organizationPublicId: string,
  publicId: string,
  query: Pick<CatalogQuery, 'capability' | 'cursor' | 'limit'> & { targetFingerprint?: string } = {},
) {
  return pdoJson<ProviderVerificationPage>(withQuery(
    `${organizationPath(organizationPublicId)}/provider-connections/${requiredSegment(publicId, 'connectionPublicId')}/verifications`,
    {
      capability: query.capability,
      cursor: query.cursor,
      limit: query.limit,
      target_fingerprint: query.targetFingerprint,
    },
  ))
}

export function setProviderTargetPolicy(
  organizationPublicId: string,
  input: CatalogTargetPolicyUpdate,
) {
  return pdoJson<CatalogTargetPolicyView>(
    `${organizationPath(organizationPublicId)}/provider-target-policies`,
    { ...jsonBody(input), method: 'PUT' },
  )
}

export function listServiceRoles(organizationPublicId: string) {
  return pdoJson<ServiceRolePage>(
    `${organizationPath(organizationPublicId)}/service-roles`,
  )
}

export function assignServiceRole(
  organizationPublicId: string,
  roleId: string,
  input: ServiceRoleAssignmentUpdate,
) {
  return pdoJson<ServiceRoleAssignmentView>(
    `${organizationPath(organizationPublicId)}/service-roles/${requiredSegment(roleId, 'roleId')}/assignment`,
    { ...jsonBody(input), method: 'PUT' },
  )
}

export function clearServiceRole(
  organizationPublicId: string,
  roleId: string,
  expectedVersion: number,
) {
  return pdoJson<void>(withQuery(
    `${organizationPath(organizationPublicId)}/service-roles/${requiredSegment(roleId, 'roleId')}/assignment`,
    { expected_version: expectedVersion },
  ), { method: 'DELETE' })
}
