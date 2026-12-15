import { pdoApiUrl, pdoJson } from '@/lib/pdo-api'
import { scopeQueryString, type ClientSessionScope } from '@/lib/session-scope'

export type TerminalSessionInfo = {
  terminal_id: string
  pid: number
  shell: string
  cols: number
  rows: number
  alive: boolean
}

export type TerminalSessionList = {
  ok: boolean
  sessions: TerminalSessionInfo[]
}

/** Build the /ws/terminals URL; session auth rides the HttpOnly cookie. */
export function terminalSocketUrl(shell?: string) {
  const query = new URLSearchParams()
  if (shell) {
    query.set('shell', shell)
  }
  const base = window.location.href
  const suffix = query.size > 0 ? `?${query.toString()}` : ''
  const url = new URL(pdoApiUrl(`/ws/terminals${suffix}`), base)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export function listTerminals() {
  return pdoJson<TerminalSessionList>('/api/terminals')
}
