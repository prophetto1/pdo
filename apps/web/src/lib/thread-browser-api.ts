import { pdoJson } from '@/lib/pdo-api'
import type { SessionFeatureScope } from '@/lib/session-activity-route'

export type ThreadBrowserTab = { id: string; title: string; runtime: string; controller: 'runtime' | 'you' | 'operator' }
type Inventory = { items: ThreadBrowserTab[]; can_control: boolean }
type Frame = ThreadBrowserTab & { png: string }

export function threadBrowserPath(scope: SessionFeatureScope, chat: string) {
  const [org, project, session, thread] = [scope.organizationPublicId, scope.projectPublicId, scope.sessionHash, chat].map(encodeURIComponent)
  return '/api/o/' + org + '/projects/' + project + '/sessions/' + session + '/chats/' + thread + '/browser-tabs'
}

export function listThreadBrowsers(path: string, signal: AbortSignal) {
  return pdoJson<Inventory>(path, { signal })
}

export function readThreadBrowser(path: string, signal: AbortSignal) {
  return pdoJson<Frame>(path + '/frame', { signal })
}

export function changeThreadBrowserControl(path: string, action: 'claim' | 'renew' | 'release', token: string, keepalive = false) {
  return pdoJson<ThreadBrowserTab>(path + '/control', { method: 'POST', body: JSON.stringify({ action, token }), keepalive })
}

export function clickThreadBrowser(path: string, token: string, x: number, y: number) {
  return pdoJson<void>(path + '/click', { method: 'POST', body: JSON.stringify({ token, x, y }) })
}
