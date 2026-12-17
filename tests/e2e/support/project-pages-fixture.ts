import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import { expect, type Page, type Route } from '@playwright/test'
import { installDeterministicRoomSocket } from './hosted-agent-shell-fixture'

export const organization = 'org_fixture'
export const projectPagesWebOrigin = process.env.PDO_PROJECT_PAGES_WEB_ORIGIN ?? 'http://127.0.0.1:8816'
export const libraryRoute = (project = 'project_a') => `/o/${organization}/p/${project}/library`
export const roomRoute = `/o/${organization}/p/project_a/session/room_fixture/chat/chat_fixture`
const names = { project_a: 'Alpha project', project_b: 'Beta project' }
type ProjectId = keyof typeof names
const webRequire = createRequire(path.resolve('apps/web/package.json'))
const monacoRoot = path.dirname(webRequire.resolve('monaco-editor/package.json'))
const monacoVersion = JSON.parse(readFileSync(path.join(monacoRoot, 'package.json'), 'utf8')).version
const monacoPrefix = `https://cdn.jsdelivr.net/npm/monaco-editor@${monacoVersion}/min/vs/`
async function localMonaco(route: Route) {
  const relative = decodeURIComponent(route.request().url().slice(monacoPrefix.length).split('?')[0])
  const base = path.join(monacoRoot, 'min/vs')
  const file = path.resolve(base, relative)
  if (!file.startsWith(base + path.sep)) throw new Error('Monaco fixture path escaped the installed package.')
  const ext = path.extname(file)
  return route.fulfill({ body: readFileSync(file), contentType: ext === '.js' ? 'text/javascript' : ext === '.css' ? 'text/css' : ext === '.ttf' ? 'font/ttf' : 'application/octet-stream' })
}

/** All auth, API, object-storage and room traffic is disposable in-process data. */
export async function installProjectPagesFixture(page: Page, options: {
  viewer?: string; activeProject?: ProjectId; access?: 'allowed' | 'denied'; chat?: boolean
  roomMessages?: Array<Record<string, unknown>>
  secondProjectRoom?: boolean
  theme?: 'day' | 'night'; browserScheme?: 'dark' | 'light'
  role?: 'owner' | 'editor' | 'viewer'; routines?: boolean; seedRoutine?: boolean; noPrimaryRoom?: boolean
  failRun?: boolean
  delayUpload?: 'reservation' | 'put' | 'complete'; reserveStatus?: 403 | 409
} = {}) {
  const requests: string[] = []; const unexpected: string[] = []
  let activeProject = options.activeProject ?? 'project_a'
  let viewer = options.viewer ?? 'viewer_a'
  let authorized = true
  let uploadDelay = options.delayUpload
  const pending: Array<() => void> = []
  const reservations = new Map<string, { filename: string; project: ProjectId; bytes: number }>()
  const uploaded: Record<ProjectId, object[]> = { project_a: [], project_b: [] }
  const primaryRoom = options.noPrimaryRoom ? null : { session_hash: 'room_fixture', title: 'Fixture room', url: `/o/${organization}/p/project_a/session/room_fixture/chat` }
  const routineAgent = { public_id: 'agent_fixture', name: 'reviewer', label: 'Reviewer' }
  const routineRows: Record<ProjectId, object[]> = { project_a: [], project_b: [] }
  const routineRuns = new Map<string, object[]>()
  let nextRoutine = 0
  if (options.seedRoutine) {
    routineRows.project_a.push({
      id: 'routine_seed',
      name: 'Existing routine',
      instructions: 'Review the project changes.',
      agent: routineAgent,
      target_room: primaryRoom,
      schedule: { kind: 'daily', interval_minutes: null, hour: 9, minute: 0, days: [1, 2, 3, 4, 5], timezone: 'UTC' },
      status: 'active',
      next_run_at: '2026-12-12T09:00:00Z',
      last_run_at: null,
      last_error: '',
      created_at: '2026-12-11T09:00:00Z',
      updated_at: '2026-12-11T09:00:00Z',
    })
  }
  const addRoutineRun = (routineId: string, trigger = 'manual') => {
    const id = `run_${++nextRoutine}`
    const run = {
      id,
      status: options.failRun ? 'failed' : 'queued',
      waiting_reason: options.failRun ? '' : 'agent_runtime_offline',
      trigger,
      error_code: options.failRun ? 'routine.queue_unavailable' : '',
      error: options.failRun ? 'The routine delivery could not be enqueued.' : '',
      scheduled_for: null,
      created_at: new Date().toISOString(),
      dispatched_at: new Date().toISOString(),
      delivered_at: null,
      completed_at: null,
      expires_at: null,
      target_room: primaryRoom,
      delivery_id: id,
    }
    routineRuns.set(routineId, [...(routineRuns.get(routineId) ?? []), run])
    return run
  }
  const workspaceFiles: Record<ProjectId, Set<string>> = {
    project_a: new Set(['README.md']),
    project_b: new Set(),
  }
  const workspaceDirectories: Record<ProjectId, Set<string>> = {
    project_a: new Set(),
    project_b: new Set(),
  }
  let nextReservation = 0
  const account = () => ({ user: { id: viewer, email: `${viewer}@example.test`, display_name: viewer }, organization: { public_id: organization, name: 'Fixture organization', tier: 'local' }, project: { project_id: activeProject, name: names[activeProject] }, ...(options.chat ? { chat_session: { session_hash: 'room_fixture', chat_hash: 'chat_fixture', project_id: options.secondProjectRoom ? activeProject : 'project_a' } } : {}), default_route: `/o/${organization}/projects` })
  const asset = (project: ProjectId, artifact = false, filename = `${project}-notes.txt`) => ({ id: `${project}-${artifact ? 'artifact' : filename}`, organization_public_id: organization, project_id: project, filename: artifact ? `${project}-decision.md` : filename, mime_type: 'text/plain', byte_size: 32, source_type: artifact ? 'chat_artifact' : 'manual', source_chat_session_hash: artifact ? 'archived_source_chat' : null, source_chat_session_title: artifact ? 'Planning discussion' : null, source_artifact_id: artifact ? 'artifact_fixture' : null, checksum_sha256: null, status: 'available', created_at: '2026-12-02T00:00:00Z', updated_at: '2026-12-02T00:00:00Z' })
  const waitUpload = async (stage: typeof uploadDelay) => { if (stage === uploadDelay) await new Promise<void>((resolve) => pending.push(resolve)) }
  await page.emulateMedia({ colorScheme: options.browserScheme ?? 'light' })
  await page.addInitScript(() => {
    if (window.top === window) document.cookie = 'pdo_csrf=fixture-csrf-token; Path=/; SameSite=Lax'
  })
  if (options.chat) await installDeterministicRoomSocket(page, options.roomMessages)
  else await page.routeWebSocket('**/ws**', (socket) => { unexpected.push(`unexpected socket ${socket.url()}`); socket.close() })
  const runDir = process.env.PDO_PROJECT_PAGES_RUN_DIR
  if (runDir) page.on('close', () => writeFileSync(path.join(runDir, `network-${Date.now()}.json`), JSON.stringify({ requests, unexpected, pageClosed: true, fixtureOnly: true }, null, 2)))
  page.on('pageerror', (error) => unexpected.push(`pageerror: ${error.message}`))
  page.on('response', (response) => {
    const url = new URL(response.url())
    if (url.origin === projectPagesWebOrigin && !url.pathname.startsWith('/api/') && response.status() >= 400) unexpected.push(`static ${response.status()} ${url.pathname}`)
  })
  // Serve the exact installed editor distribution, including worker requests.
  // The application loader remains unchanged; no CDN traffic leaves this fixture.
  await page.context().route(`${monacoPrefix}**`, localMonaco)
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.href.startsWith(monacoPrefix)) return localMonaco(route)
    if (url.origin === projectPagesWebOrigin && !url.pathname.startsWith('/api/')) return route.continue()
    if (url.pathname === '/auth/local-owner/setup-status' && route.request().method() === 'GET') { requests.push(`GET ${url.pathname}`); return route.fulfill({ json: { setup_required: false } }) }
    if (url.origin === 'https://pdo-fixture.invalid') {
      requests.push(`${route.request().method()} ${url.pathname}`)
      if (url.pathname.startsWith('/upload/')) { await waitUpload('put'); return route.fulfill({ status: 200, body: '' }).catch(() => {}) }
      if (url.pathname.startsWith('/download/')) return route.fulfill({ status: 200, contentType: 'text/plain', headers: { 'Content-Disposition': 'attachment; filename="fixture.txt"' }, body: 'Synthetic download' })
    }
    unexpected.push(`external ${route.request().method()} ${url.href}`)
    return route.abort('blockedbyclient')
  })
  await page.route('**/api/**', async (route) => {
    const request = route.request(); const url = new URL(request.url()); const p = url.pathname; const method = request.method()
    requests.push(`${method} ${p}`)
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: status >= 400 ? { detail: value } : value })
    if (!authorized) return json({ message: 'Fixture session expired' }, 401)
    if (p === '/api/user/account' && method === 'GET') return json(account())
    if (p === '/api/user/active-context' && method === 'PATCH') {
      const body = request.postDataJSON()
      const validProject = body.project_public_id === 'project_a' || (options.secondProjectRoom && body.project_public_id === 'project_b')
      if (!options.chat || body.organization_public_id !== organization || !validProject || body.session_hash !== 'room_fixture' || (body.chat_hash !== undefined && body.chat_hash !== 'chat_fixture')) {
        unexpected.push(`invalid active context ${request.postData()}`); return json({ message: 'Wrong fixture scope' }, 409)
      }
      if (options.secondProjectRoom) activeProject = body.project_public_id
      return json(account())
    }
    if (p === `/api/o/${organization}/projects` && method === 'GET') return json({ items: Object.entries(names).map(([id, name], i) => ({ id: `row-${id}`, project_id: id, name, description: '', goals: '', local_path: 'C:/fixture', archived_at: null, asset_count: 2, chat_count: 0, created_at: '2026-12-02T00:00:00Z', updated_at: '2026-12-02T00:00:00Z', is_default: i === 0, membership_role: options.role ?? 'owner', sort_order: i, status: 'active', pdo: { status: 'ready', initialized: true, schema_version: 1, agent_count: 0, error_code: null } })) })
    const localRuntime = p.match(/^\/api\/organizations\/org_fixture\/projects\/([^/]+)\/local-runtime-bindings$/)
    if (localRuntime && method === 'GET') return json({ items: [], can_manage: true, enrollment_available: false, allow_insecure_loopback: true, observed_at: new Date().toISOString(), stale_after_seconds: 30 })
    const projectWorkspace = p.match(/^\/api\/o\/org_fixture\/projects\/([^/]+)\/workspace\/(tree|changes|file|diff|capabilities|directory|entry|import)$/)
    if (projectWorkspace) {
      const project = projectWorkspace[1] as ProjectId
      const resource = projectWorkspace[2]
      const repository = { repository_public_id: 'repo_fixture', project_repository_binding_id: 'binding_fixture', root: 'C:/fixture' }
      const files = workspaceFiles[project] ?? new Set<string>()
      const directories = workspaceDirectories[project] ?? new Set<string>()
      const body = method === 'GET' ? null : (() => {
        try { return request.postDataJSON() as Record<string, unknown> } catch { return null }
      })()
      const normalize = (value: unknown) => String(value ?? '').replaceAll('\\', '/').replace(/^\/+|\/+$/g, '')
      const pathFor = (parent: unknown, name: unknown) => {
        const parentValue = normalize(parent)
        const nameValue = normalize(name)
        return parentValue ? `${parentValue}/${nameValue}` : nameValue
      }
      if (resource === 'tree' && method === 'GET') {
        return json({ ...repository, files: [...files].sort(), directories: [...directories].sort(), truncated: false })
      }
      if (resource === 'changes' && method === 'GET') {
        return json({ ...repository, changes: [] })
      }
      if (resource === 'capabilities' && method === 'GET') {
        return json({
          ...repository,
          mutation: {
            state: 'available',
            adapter: 'fixture-local-v1',
            supports_rename: true,
            supports_delete: true,
            supports_recursive_delete: false,
            recovery_items: [],
          },
        })
      }
      if (resource === 'file' && method === 'GET') {
        const path = normalize(url.searchParams.get('path'))
        if (!files.has(path)) return json({ message: 'File not found' }, 404)
        const content = path === 'README.md' ? '# Fixture document\n' : 'Fixture content.\n'
        return json({ ...repository, path, content, revision: 'a'.repeat(64), size: content.length })
      }
      if (resource === 'diff' && method === 'GET') {
        const path = normalize(url.searchParams.get('path'))
        return json({ ...repository, path, original: '', modified: '# Fixture document\n', status: 'modified' })
      }
      if (resource === 'file' && method === 'POST') {
        const path = pathFor(body?.parent, body?.name)
        if (!path) return json({ message: 'name is required' }, 400)
        if (files.has(path) || directories.has(path)) return json({ message: 'already exists' }, 409)
        files.add(path)
        return json({ ...repository, path, kind: 'file', revision: 'b'.repeat(64) }, 201)
      }
      if (resource === 'directory' && method === 'POST') {
        const path = pathFor(body?.parent, body?.name)
        if (!path) return json({ message: 'name is required' }, 400)
        if (files.has(path) || directories.has(path)) return json({ message: 'already exists' }, 409)
        directories.add(path)
        return json({ ...repository, path, kind: 'directory' }, 201)
      }
      if (resource === 'entry' && method === 'PATCH') {
        const path = normalize(body?.path)
        const newName = normalize(body?.new_name)
        if (!path || !newName || newName.includes('/')) return json({ message: 'invalid rename' }, 400)
        if (files.has(path) || directories.has(path)) {
          const parent = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''
          const newPath = parent ? `${parent}/${newName}` : newName
          if (files.has(newPath) || directories.has(newPath)) return json({ message: 'already exists' }, 409)
          const isDirectory = directories.has(path)
          if (isDirectory) {
            directories.delete(path)
            directories.add(newPath)
          } else {
            files.delete(path)
            files.add(newPath)
          }
          return json({ ...repository, path, new_path: newPath, kind: isDirectory ? 'directory' : 'file' })
        }
        return json({ message: 'entry not found' }, 404)
      }
      if (resource === 'entry' && method === 'DELETE') {
        const path = normalize(body?.path)
        if (files.has(path)) {
          files.delete(path)
          return json({ ...repository, path, kind: 'file' })
        }
        if (directories.has(path)) {
          const hasChild = [...files, ...directories].some((entry) => entry.startsWith(`${path}/`))
          if (hasChild) return json({ message: 'folder is not empty' }, 409)
          directories.delete(path)
          return json({ ...repository, path, kind: 'directory' })
        }
        return json({ message: 'entry not found' }, 404)
      }
      if (resource === 'import' && method === 'POST') {
        const path = pathFor(url.searchParams.get('parent'), url.searchParams.get('name'))
        if (!path) return json({ message: 'name is required' }, 400)
        if (files.has(path) || directories.has(path)) return json({ message: 'already exists' }, 409)
        files.add(path)
        return json({ ...repository, path, kind: 'file' }, 201)
      }
      return json({ message: 'Unhandled workspace method' }, 405)
    }
    const match = p.match(/^\/api\/o\/org_fixture\/projects\/([^/]+)\/library(.*)$/)
    if (match) {
      const project = match[1] as ProjectId; const suffix = match[2]
      if (!(project in names) || options.access === 'denied') return json({ message: 'Library access denied' }, 403)
      if (suffix === '/assets' && method === 'GET') {
        const category = url.searchParams.get('category')
        return json({ items: category === 'artifacts' ? [asset(project, true)] : category === 'files' ? [asset(project), ...uploaded[project]] : [asset(project), asset(project, true), ...uploaded[project]] })
      }
      if (suffix === '/uploads/config' && method === 'GET') return json({ max_file_bytes: 1048576, max_files_per_batch: 3, presign_expires_seconds: 60, accepted_mime_types: ['text/plain'], accepted_extensions: ['.txt'], storage_kind: 'synthetic' })
      if (suffix === '/uploads' && method === 'POST') {
        if (options.reserveStatus) return json({ message: `Fixture reservation denied ${options.reserveStatus}` }, options.reserveStatus)
        const body = request.postDataJSON(); const id = `reservation_${++nextReservation}`
        reservations.set(id, { project, filename: body.filename, bytes: body.expected_bytes })
        await waitUpload('reservation')
        return json({ reservation_id: id, organization_public_id: organization, project_id: project, ...body, status: 'reserved', expires_at: null, created_at: null, updated_at: null, upload: { url: `https://pdo-fixture.invalid/upload/${id}`, method: 'PUT', headers: {}, kind: 'synthetic' } })
      }
      const complete = suffix.match(/^\/uploads\/([^/]+)\/complete$/)
      if (complete && method === 'POST') {
        const reservation = reservations.get(complete[1])
        if (!reservation || reservation.project !== project) return json({ message: 'Wrong reservation scope' }, 409)
        await waitUpload('complete')
        const completed = asset(project, false, reservation.filename)
        uploaded[project].push(completed)
        await json({ asset: completed }); requests.push(`RESULT complete ${complete[1]}`); return
      }
      if (/^\/uploads\/[^/]+$/.test(suffix) && method === 'DELETE') return json({ reservation_id: suffix.split('/').at(-1), status: 'cancelled' })
      if (/^\/assets\/[^/]+\/download-url$/.test(suffix) && method === 'POST') return json({ download_url: `https://pdo-fixture.invalid/download/${project}`, filename: 'fixture.txt', mime_type: 'text/plain', byte_size: 18, expires_in_seconds: 60 })
    }
    if (method === 'GET' && [
      `/api/o/${organization}/projects/project_a/skills`,
      `/api/o/${organization}/projects/project_a/issues`,
      `/api/o/${organization}/projects/project_a/issues/boards`,
      `/api/o/${organization}/projects/project_a/knowledge-bases`,
    ].includes(p)) return json({ items: [], limit: 100, offset: 0 })
    if (options.routines) {
      const projectRoot = `/api/o/${organization}/projects/project_a`
      if (p === `${projectRoot}/agent-definitions` && method === 'GET') {
        return json({ items: [{ id: 'definition_fixture', organization_public_id: organization, project_id: 'project_a', public_id: routineAgent.public_id, name: routineAgent.name, label: routineAgent.label, description: '', role: 'worker', agent_type: 'project-agent', permissions: [], capabilities: [], tools: [], skills: [], restrictions: [], provider: 'codex', connection_id: 'legacy', connection_kind: 'legacy', model: 'fixture', harness_id: 'legacy', lifecycle_state: 'published', created_at: 0, updated_at: 0, manifest_sha256: 'a'.repeat(64) }] })
      }
      if (p === `${projectRoot}/routines` && method === 'GET') {
        return json({ items: routineRows.project_a, primary_room: primaryRoom })
      }
      if (p === `${projectRoot}/routines` && method === 'POST') {
        const body = request.postDataJSON() as { name?: string; instructions?: string; schedule?: Record<string, unknown> }
        const id = `routine_${++nextRoutine}`
        const row = {
          id,
          name: String(body.name ?? 'New routine'),
          instructions: String(body.instructions ?? ''),
          agent: routineAgent,
          target_room: primaryRoom,
          schedule: { kind: 'daily', interval_minutes: null, hour: 9, minute: 0, days: [1, 2, 3, 4, 5], timezone: 'UTC', ...(body.schedule ?? {}) },
          status: 'active',
          next_run_at: '2026-12-12T09:00:00Z',
          last_run_at: null,
          last_error: '',
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        }
        routineRows.project_a.push(row)
        return json(row, 201)
      }
      const routine = p.match(/^\/api\/o\/org_fixture\/projects\/project_a\/routines\/([^/]+)(\/run|\/runs)?$/)
      if (routine) {
        const row = routineRows.project_a.find((entry) => (entry as { id: string }).id === routine[1])
        if (!row) return json({ message: 'Routine not found' }, 404)
        if (routine[2] === '/runs' && method === 'GET') return json({ items: routineRuns.get(routine[1]) ?? [] })
        if (routine[2] === '/run' && method === 'POST') return json(addRoutineRun(routine[1]), 202)
        if (!routine[2] && method === 'GET') return json({ ...row, recent_runs: routineRuns.get(routine[1]) ?? [] })
        if (!routine[2] && method === 'PATCH') {
          const body = request.postDataJSON() as Record<string, unknown>
          Object.assign(row as object, body, { updated_at: new Date().toISOString() })
          return json(row)
        }
        if (!routine[2] && method === 'DELETE') return route.fulfill({ status: 204, body: '' })
      }
    }
    if (method === 'GET') {
      if (p === '/api/themes') return json({ items: [], selected_theme: options.theme ?? 'night' })
      if (p === '/api/settings') return json({ selected_theme: options.theme ?? 'night' })
      if (p === '/api/status') return json({ paused: false, agents: [] })
      if (p === '/api/platform-operator/access') return json({ allowed: true, email: account().user.email, scope: 'platform-operator' })
      if (p === '/api/local-runtime/access') return json({ allowed: true, email: account().user.email, scope: 'local-runtime' })
      if (p === '/api/voice/status') return json({ surface: 'pdo.chat', mode: 'disabled', enabled_surfaces: [], capabilities: { stt: { available: false, reason: 'Fixture disabled' }, tts: { available: false, reason: 'Fixture disabled' } } })
      if (options.chat) {
        // Deliberately reuse chat/session IDs across projects to detect an incomplete client key.
        const project = options.secondProjectRoom && p.startsWith(`/api/o/${organization}/projects/project_b/`) ? 'project_b' : 'project_a'
        const projectRoot = `/api/o/${organization}/projects/${project}`; const roomRoot = `${projectRoot}/conversations/room_fixture`
        const repository = { repository_public_id: 'repo_fixture', repository_attachment_public_id: 'attach_fixture' }
        if (p === roomRoot || p === `${projectRoot}/conversations/recent`) {
          const conversation = { id: 'room_fixture', title: project === 'project_a' ? 'Fixture room' : 'Beta room', selected_repository: 'C:/fixture', selected_branch: 'fixture', git_provider: 'local', status: 'active', project_id: project, url: roomRoute.replace('/project_a/', `/${project}/`) }
          return json(p === roomRoot ? conversation : { items: [conversation], next_page_id: null })
        }
        if (p === `${projectRoot}/sessions/room_fixture/chats`) return json({ items: [{ chat_hash: 'chat_fixture', session_hash: 'room_fixture', title: 'Main', is_main: true, is_open: true, position: 0, status: 'active', archived_at: null, has_unread: false }], open_chat_hashes: ['chat_fixture'] })
        if (p === `${roomRoot}/workspace/tree`) return json({ ...repository, root: 'C:/fixture', files: ['README.md'], directories: [], truncated: false })
        if (p === `${roomRoot}/workspace/changes`) return json({ ...repository, root: 'C:/fixture', changes: [] })
        if (p === `${roomRoot}/workspace/capabilities`) return json({ ...repository, mutation: { state: 'available', recovery_items: [] } })
        if (p === `${roomRoot}/workspace/file`) return json({ ...repository, path: url.searchParams.get('path'), content: '# Fixture document\n', revision: 'a'.repeat(64), size: 19 })
        if (p === '/api/platform-operator/room-invocation-options') return json({ actors: [], runtime_sessions: [], repository: { continuity_status: 'attached', id: 'repo_fixture', name: 'Fixture' } })
        if (p.endsWith('/agent-definitions')) return json({ items: [] })
        if (p.endsWith('/agent-definitions/capabilities')) return json({ catalog_version: 1, providers: [], connections: [], models: [], harnesses: [], execution_options: [], truncated: false })
      }
    }
    unexpected.push(`${method} ${p}`); return json({ message: 'Unhandled fixture endpoint' }, 404)
  })
  return {
    requests, unexpected,
    releaseUpload: () => { uploadDelay = undefined; pending.splice(0).forEach((resolve) => resolve()) },
    switchProject: async (project: ProjectId) => {
      activeProject = project
      await page.getByRole('link', { name: 'Projects', exact: true }).click()
      await page.getByRole('button', { name: `More actions for ${names[project]}` }).click()
      await page.getByRole('menuitem', { name: 'Files', exact: true }).click()
      await expect(page).toHaveURL(libraryRoute(project))
      await page.getByRole('link', { name: 'Project Files', exact: true }).click()
      await expect(page).toHaveURL(`/o/${organization}/p/${project}/project-files`)
    },
    expire: () => { authorized = false },
    setViewer: (id: string) => { viewer = id; authorized = true },
  }
}
