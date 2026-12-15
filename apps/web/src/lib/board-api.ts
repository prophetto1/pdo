import type {
  CapabilityTab,
  LockedItem,
  PinItem,
  RuleItem,
} from '@/components/workbench/board/types'
import { pdoJson } from '@/lib/pdo-api'
import { scopedApiPath, type ClientSessionScope } from '@/lib/session-scope'

export async function fetchBoardCapabilities() {
  return pdoJson<{ tabs: CapabilityTab[] }>('/api/right-rail/capabilities')
}

export function listRules(scope: ClientSessionScope) {
  return pdoJson<RuleItem[]>(scopedApiPath('/api/rules', scope))
}

export function createRule(
  scope: ClientSessionScope,
  body: { reason: string; status: string; text: string }
) {
  return pdoJson<RuleItem>(scopedApiPath('/api/rules', scope), {
    body: JSON.stringify(body),
    method: 'POST',
  })
}

export function updateRule(
  scope: ClientSessionScope,
  ruleId: number,
  body: Record<string, unknown>
) {
  return pdoJson<RuleItem>(scopedApiPath(`/api/rules/${ruleId}`, scope), {
    body: JSON.stringify(body),
    method: 'PATCH',
  })
}

export function deleteRule(scope: ClientSessionScope, ruleId: number) {
  return pdoJson(scopedApiPath(`/api/rules/${ruleId}`, scope), { method: 'DELETE' })
}

export function listLocked(scope: ClientSessionScope) {
  return pdoJson<LockedItem[]>(scopedApiPath('/api/locked', scope))
}

export function createLocked(
  scope: ClientSessionScope,
  body: { details: string; reason: string; sender: string; text: string }
) {
  return pdoJson<LockedItem>(scopedApiPath('/api/locked', scope), {
    body: JSON.stringify(body),
    method: 'POST',
  })
}

export function updateLocked(
  scope: ClientSessionScope,
  lockedId: number,
  body: Record<string, unknown>
) {
  return pdoJson<LockedItem>(scopedApiPath(`/api/locked/${lockedId}`, scope), {
    body: JSON.stringify(body),
    method: 'PATCH',
  })
}

export function deleteLocked(scope: ClientSessionScope, lockedId: number) {
  return pdoJson(scopedApiPath(`/api/locked/${lockedId}`, scope), { method: 'DELETE' })
}

export function listPins(scope: ClientSessionScope) {
  return pdoJson<PinItem[]>(scopedApiPath('/api/pins', scope))
}

export function createPin(scope: ClientSessionScope, messageId: number) {
  return pdoJson<PinItem>(scopedApiPath('/api/pins', scope), {
    body: JSON.stringify({ message_id: messageId }),
    method: 'POST',
  })
}

export function updatePin(
  scope: ClientSessionScope,
  messageId: number,
  action: 'done' | 'reopen' | 'remove'
) {
  return pdoJson(scopedApiPath(`/api/pins/${messageId}`, scope), {
    body: JSON.stringify({ action }),
    method: 'PATCH',
  })
}

export function clearPins(scope: ClientSessionScope) {
  return pdoJson(scopedApiPath('/api/pins', scope), { method: 'DELETE' })
}
