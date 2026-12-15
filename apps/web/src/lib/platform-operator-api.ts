/** Local-runtime host access API — not tenant user settings. */

import { pdoJson } from '@/lib/pdo-api'

export const PLATFORM_OPERATOR_ACCESS_PATH = '/api/local-runtime/access'

export function getPlatformOperatorAccess() {
  return pdoJson<unknown>(PLATFORM_OPERATOR_ACCESS_PATH)
}
