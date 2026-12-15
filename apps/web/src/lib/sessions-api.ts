import { pdoJson } from '@/lib/pdo-api'
import { scopedApiPath, type ClientSessionScope } from '@/lib/session-scope'

/** A starter session template (code-review / debate / design-critique / planning, + custom). */
export type SessionTemplate = {
  id: string
  name: string
  description?: string
  roles?: string[]
  is_custom?: boolean
}

export type StartSessionInput = {
  template_id: string
  channel?: string
  goal?: string
}

export type SessionRecord = {
  id: number
  template_id: string
  channel: string
  [key: string]: unknown
}

/** GET /api/sessions/templates — built-in + custom session templates (backend: session_store.get_templates()). */
export function listSessionTemplates(scope: ClientSessionScope) {
  return pdoJson<SessionTemplate[]>(scopedApiPath('/api/sessions/templates', scope))
}

/** POST /api/sessions/start — start a session from a template on the scoped chat (backend resolves board scope). */
export function startSession(scope: ClientSessionScope, input: StartSessionInput) {
  return pdoJson<SessionRecord>(scopedApiPath('/api/sessions/start', scope), {
    method: 'POST',
    body: JSON.stringify({ channel: 'general', ...input }),
  })
}
