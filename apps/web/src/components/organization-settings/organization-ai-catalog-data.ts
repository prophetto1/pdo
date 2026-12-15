import {
  listCatalogTargets,
  listLlmModels,
  listProviderCatalog,
  listProviderConnections,
  type CatalogTarget,
  type CatalogTargetSummary,
  type LlmModelDescriptor,
  type ProviderCapability,
  type ProviderConnectionDetail,
  type ProviderSummaryView,
} from '@/lib/organization-ai-api'

export const PROVIDER_CAPABILITIES: ReadonlyArray<ProviderCapability> = [
  'llm',
  'stt',
  'tts',
]

const PAGE_LIMIT = 100
const PAGE_GUARD = 250
const CATALOG_PAGE_TIMEOUT_MS = 120_000

async function collectCursorPages<T>(
  loadPage: (cursor: string | null) => Promise<{
    items: ReadonlyArray<T>
    next_cursor?: string | null
  }>,
) {
  const items: T[] = []
  const seenCursors = new Set<string>()
  let cursor: string | null = null

  for (let pageIndex = 0; pageIndex < PAGE_GUARD; pageIndex += 1) {
    const page = await loadPage(cursor)
    items.push(...page.items)
    const nextCursor = page.next_cursor?.trim() || null
    if (!nextCursor) return items
    if (seenCursors.has(nextCursor)) {
      throw new Error('The provider catalog returned a repeated cursor.')
    }
    seenCursors.add(nextCursor)
    cursor = nextCursor
  }

  throw new Error('The provider catalog exceeded the safe page limit.')
}

export function listAllProviderCatalog(organizationPublicId: string) {
  return collectCursorPages<ProviderSummaryView>((cursor) => (
    listProviderCatalog(organizationPublicId, { cursor, limit: PAGE_LIMIT })
  ))
}

export function listAllProviderConnections(organizationPublicId: string) {
  return collectCursorPages<ProviderConnectionDetail>((cursor) => (
    listProviderConnections(organizationPublicId, {
      cursor,
      includeDisabled: true,
      limit: PAGE_LIMIT,
    })
  ))
}

export function listAllLlmModels(
  organizationPublicId: string,
  providerId: string,
) {
  return collectCursorPages<LlmModelDescriptor>((cursor) => (
    listLlmModels(organizationPublicId, {
      cursor,
      limit: PAGE_LIMIT,
      providerId,
    })
  ))
}

export async function listAllCapabilityTargets(
  organizationPublicId: string,
  capability: ProviderCapability,
  providerId?: string,
) {
  return collectCursorPages<CatalogTargetSummary>((cursor) => (
    listCatalogTargets(organizationPublicId, {
      capability,
      cursor,
      limit: PAGE_LIMIT,
      providerId: providerId || null,
    }, {
      // The generated LLM catalog can legitimately take longer than PDO's
      // ordinary request budget on a cold composition. Keep the wider budget
      // local to complete catalog reads instead of weakening every API call.
      signal: AbortSignal.timeout(CATALOG_PAGE_TIMEOUT_MS),
    })
  ))
}

export async function listAllProviderTargets(
  organizationPublicId: string,
  providerId: string,
) {
  const groups = await Promise.all(
    PROVIDER_CAPABILITIES.map((capability) => (
      listAllCapabilityTargets(organizationPublicId, capability, providerId)
    )),
  )
  return groups.flat()
}

export function targetDisplayName(target: CatalogTargetSummary) {
  const displayName = target.descriptor.display_name
  if (typeof displayName === 'string' && displayName.trim()) return displayName
  if (target.target.capability === 'llm') return target.target.model_id
  if (target.target.capability === 'stt') {
    return `${target.target.service_id} · ${target.target.model_id}`
  }
  return `${target.target.service_id} · ${target.target.voice_id}`
}

export function targetTechnicalId(target: CatalogTarget) {
  if (target.capability === 'llm') {
    return `${target.provider_id}/${target.model_id}${target.variant_id ? `#${target.variant_id}` : ''}`
  }
  if (target.capability === 'stt') {
    return `${target.provider_id}/${target.service_id}/${target.model_id}`
  }
  return `${target.provider_id}/${target.service_id}/${target.model_id}/${target.voice_id}`
}
