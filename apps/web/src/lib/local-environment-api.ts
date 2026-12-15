import { pdoJson } from '@/lib/pdo-api'

const RESPONSE_CAPTURE_ENDPOINT =
  '/api/local-runtime/local-environment/response-capture'

export type ResponseCapturePaths = {
  pdo_home: string
  config_file: string
  codex_sessions: string
}

export type ResponseCaptureStatus = {
  schema_version: number
  enabled: boolean
  minimum_final_lines: number
  destination: string
  config_exists: boolean
  destination_exists: boolean
  source_exists: boolean
  paths: ResponseCapturePaths
}

export type ResponseCaptureUpdate = {
  enabled: boolean
  minimum_final_lines: number
  destination: string
}

export type ResponseCaptureRunItem = {
  source_timestamp: string | null
  item_id: string
  line_count: number
  file_name: string
  status: 'captured' | 'already_captured' | 'recovered' | 'conflict'
}

export type ResponseCaptureRunResult = {
  enabled: boolean
  minimum_final_lines: number
  destination: string
  source: string
  skipped_reason: 'disabled' | 'source_missing' | null
  files_scanned: number
  finals_seen: number
  qualifying: number
  captured: number
  already_captured: number
  recovered: number
  below_threshold: number
  parse_errors: number
  conflicts: number
  completed_at: string
  items: ResponseCaptureRunItem[]
}

export function getResponseCaptureStatus() {
  return pdoJson<ResponseCaptureStatus>(RESPONSE_CAPTURE_ENDPOINT)
}

export function saveResponseCaptureSettings(input: ResponseCaptureUpdate) {
  return pdoJson<ResponseCaptureStatus>(RESPONSE_CAPTURE_ENDPOINT, {
    method: 'PUT',
    body: JSON.stringify(input),
  })
}

export function runResponseCapture() {
  return pdoJson<ResponseCaptureRunResult>(`${RESPONSE_CAPTURE_ENDPOINT}/run`, {
    method: 'POST',
  })
}

