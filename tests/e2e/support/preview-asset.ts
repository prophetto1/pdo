import type { Route } from '@playwright/test'

/** Proxy a preview-server asset, retrying one transient socket reset on the idempotent GET. */
export async function fulfillPreviewAsset(route: Route, href: string) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await route.fulfill({ response: await route.fetch({ url: href }) })
    } catch (error) {
      if (attempt > 0 || !/ECONNRESET/.test(String(error))) throw error
    }
  }
}
