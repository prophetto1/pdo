/**
 * Contract-bound API helpers (endpoint-contracts governance, rule
 * "registry-backed-observability").
 *
 * Product code calls these typed helpers; raw `pdoJson('/api/...')`
 * literals are low-level transport reserved for `pdo-api.ts` and the
 * existing `lib/*-api.ts` compatibility modules (the boundary test in
 * scripts/tests enforces this).
 */

import { pdoJson } from '@/lib/pdo-api'

export type EndpointContractMetadata = {
  area: string
  auth: string
  canonical_status: 'canonical' | 'legacy' | 'internal' | 'redirect_helper'
  data_owner: string
  method: string
  operation: string
  path: string
  proxy: string
  purpose: string
  request_model: string
  response_model: string
  route_name: string
  scope: 'public' | 'user' | 'workspace' | 'workspace_session' | 'runtime' | 'global'
  span_name: string
  surface: string
}

export type EndpointContractCoverage = {
  total_routes: number
  contracted_routes: number
  uncontracted_routes: string[]
  orphan_contracts: string[]
}

export type ObservabilityStatus = {
  status: string
  service_name: string
  logfire_configured: boolean
  logfire_enabled: boolean
  metrics_sink: string
  observability_stack: string[]
  otel_exporter_otlp_endpoint: string
  otel_jaeger_ui_url: string
  otel_service_name: string
  otel_traces_exporter: string
  traces_sink: string
}

export type ObservabilitySpan = {
  attributes: Record<string, unknown>
  duration_ms: number | null
  end_ns: number | null
  name: string | null
  span_id: string | null
  start_ns: number | null
  status: string | null
  trace_id: string | null
}

export type ObservabilityMetricPoint = {
  attributes: Record<string, unknown>
  bucket_counts?: number[]
  count?: number
  explicit_bounds?: number[]
  name?: string
  sum?: number
  time_unix_nano?: number
  unit?: string
  value?: number
}

export type ObservabilityEnvelope<T> = {
  errors: string[]
  exporter: string
  items: T[]
  note: string | null
  redacted_attribute_count: number
  sink: string
}

export type ObservabilityHealth = {
  checked_at: string
  collector_reachable: boolean | null
  errors: string[]
  exporter: string
  jaeger_reachable: boolean | null
  metrics_sink: string
  notes: string[]
  traces_sink: string
}

export function getObservabilityStatus() {
  return pdoJson<ObservabilityStatus>('/observability/status')
}

export function getObservabilityHealth() {
  return pdoJson<ObservabilityHealth>('/observability/health')
}

export function getRecentSpans(limit = 100) {
  return pdoJson<ObservabilityEnvelope<ObservabilitySpan>>(`/observability/traces?limit=${limit}`)
}

export function getRuntimeMetrics(limit = 100) {
  return pdoJson<ObservabilityEnvelope<ObservabilityMetricPoint>>(`/observability/metrics?limit=${limit}`)
}

export function getObservedEndpoints() {
  return pdoJson<EndpointContractMetadata[]>('/observability/endpoints')
}

export function getEndpointContractCoverage() {
  return pdoJson<EndpointContractCoverage>('/schemas/endpoint-contracts/status')
}
