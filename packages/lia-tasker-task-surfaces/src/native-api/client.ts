/* AUTO-GENERATED companion — regenerate via pnpm run openapi:generate
 * Types: ./schema.d.ts  Spec: ./openapi.json
 */
import createClient from 'openapi-fetch'
import type { paths } from './schema'

export type LiaOpenApiPaths = paths

export type LiaOpenApiClient = ReturnType<typeof createLiaOpenApiClient>

export type CreateLiaOpenApiClientOptions = {
  /** API base (e.g. same-origin /__lia-api). Trailing slash is stripped. */
  baseUrl: string
  fetch?: typeof fetch
  headers?: HeadersInit
  credentials?: RequestCredentials
}

/**
 * Product OpenAPI client. Hand modules may only wrap this for auth/retries/cache/product adapters.
 */
export function createLiaOpenApiClient(options: CreateLiaOpenApiClientOptions) {
  const baseUrl = options.baseUrl.replace(/\/$/, '')
  return createClient<paths>({
    baseUrl,
    fetch: options.fetch,
    credentials: options.credentials ?? 'include',
    headers: options.headers,
  })
}
