/**
 * Observability API surface — re-exports the contract-bound helpers from
 * `pdo-api-contracts.ts` so existing imports keep working while the
 * endpoint metadata types stay registry-shaped.
 */

export {
  getEndpointContractCoverage,
  getObservabilityHealth,
  getObservabilityStatus,
  getObservedEndpoints,
  getRecentSpans,
  getRuntimeMetrics,
} from '@/lib/pdo-api-contracts'

export type {
  EndpointContractCoverage,
  EndpointContractMetadata,
  EndpointContractMetadata as ObservedEndpoint,
  ObservabilityEnvelope,
  ObservabilityHealth,
  ObservabilityMetricPoint,
  ObservabilitySpan,
  ObservabilityStatus,
} from '@/lib/pdo-api-contracts'
