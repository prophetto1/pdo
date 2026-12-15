import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { TaskerProjectTasksSurface, type TaskerSurfaceView } from '@lia/tasker-task-surfaces/project-tasks'
import { TaskerToaster } from '@lia/tasker-task-surfaces/toaster'
import { createNativeTaskSurface, createTaskQueryHost, type NativeTaskSurface } from '@lia/tasker-task-surfaces/native-api'

import { projectIssuesRoute, projectTasksRoute } from '@/lib/app-routes'
import { registerClientStateFence } from '@/lib/client-state-reset'
import { PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import { createPdoTaskerSession, readProjectTaskerMembers, taskerAssetUploader, type TaskerMember } from '@/lib/tasker-client'
import type { UserAccount } from '@/lib/user-api'
import './project-tasks.css'

const views = new Set<TaskerSurfaceView>(['board', 'list', 'backlog', 'calendar', 'gantt'])
type Scope = { organizationPublicId: string; projectPublicId: string }
type ProjectTasksState = {
  nativeTasks: NativeTaskSurface
  session: ReturnType<typeof createPdoTaskerSession>
  upload: ReturnType<typeof taskerAssetUploader>
  members: TaskerMember[]
  role: TaskerMember['role']
}

export default function ProjectTasks({ origin, account, scope }: { origin: string; account: UserAccount; scope: Scope }) {
  const { organizationPublicId, projectPublicId } = scope
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { taskId: expandedTaskId } = useParams()
  const [search, setSearch] = useSearchParams()
  const requestedView = search.get('view') as TaskerSurfaceView
  const view = views.has(requestedView) ? requestedView : 'board'
  const taskId = expandedTaskId ?? search.get('taskId') ?? undefined
  const base = projectTasksRoute(scope)
  const [state, setState] = useState<ProjectTasksState>()
  const [failure, setFailure] = useState<'access' | 'unavailable'>()
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const project = { organizationPublicId, projectPublicId }
    const boundScope = { ...project, accountUserId: account.user.id }
    const session = createPdoTaskerSession(origin, boundScope, controller.signal)
    const upload = taskerAssetUploader(project, controller.signal)
    const host = createTaskQueryHost(queryClient, {
      accountQueryKey: QUERY_KEYS.user.account,
      baseUrl: origin,
      fetch: session.transport,
      onUnauthorized: session.invalidate,
      registerFence: registerClientStateFence,
      storage: window.sessionStorage,
    })
    let lease: ReturnType<typeof host.acquire> | undefined
    void Promise.all([session.getSession(), readProjectTaskerMembers(project, controller.signal)])
      .then(([role, members]) => {
        if (controller.signal.aborted) return
        lease = host.acquire(boundScope)
        setState({ session, nativeTasks: createNativeTaskSurface(lease), members: members.items, role, upload })
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setFailure(error instanceof PdoApiError && [403, 404].includes(error.status) ? 'access' : 'unavailable')
      })
    return () => {
      controller.abort()
      lease?.release()
      host.dispose()
    }
  }, [account.user.id, attempt, organizationPublicId, origin, projectPublicId, queryClient])

  function routeToTask(id: string, destination = scope) {
    const next = new URLSearchParams(search)
    next.delete('taskId')
    const query = next.toString()
    return `${projectTasksRoute(destination)}/task/${encodeURIComponent(id)}${query ? `?${query}` : ''}`
  }

  function closeDetail() {
    const next = new URLSearchParams(search)
    next.delete('taskId')
    navigate(`${base}${next.size ? `?${next}` : ''}`, { replace: true })
  }

  if (failure) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-sm" role="alert">
        <p>{failure === 'access' ? 'Tasks are unavailable for this project.' : 'Tasks could not load.'}</p>
        {failure === 'unavailable' && <button type="button" className="underline" onClick={() => {
          setFailure(undefined)
          setState(undefined)
          setAttempt((value) => value + 1)
        }}>Try again</button>}
        <Link to={projectIssuesRoute(scope)} className="underline">Open Issues</Link>
      </div>
    )
  }
  if (!state) return <div role="status" className="p-6 text-sm">Loading tasks…</div>

  return (
    <div className="pdo-project-tasks h-full min-h-0">
      <TaskerProjectTasksSurface
        {...scope}
        organizationName={account.organization?.public_id === organizationPublicId ? account.organization.name : null}
        currentUser={{ id: account.user.id, name: account.user.display_name, email: account.user.email }}
        membershipRole={state.role}
        members={state.members}
        nativeTasks={state.nativeTasks}
        serviceBaseUrl={origin}
        invalidateCookieSession={state.session.invalidate}
        transport={state.session.transport}
        withCookieSession={state.session.withCookieSession}
        uploadTaskAsset={state.upload}
        expanded={Boolean(expandedTaskId)}
        routeOwnsViewMode
        taskId={taskId}
        view={view}
        onTaskIdChange={(id) => {
          if (expandedTaskId) {
            if (id) navigate(routeToTask(id), { replace: true })
            else closeDetail()
            return
          }
          const next = new URLSearchParams(search)
          if (id) next.set('taskId', id)
          else next.delete('taskId')
          setSearch(next, { replace: true })
        }}
        onExpandedChange={(expanded) => {
          if (expanded && taskId) navigate(routeToTask(taskId))
          else if (!expanded && expandedTaskId) closeDetail()
        }}
        onProjectTaskChange={(project, id) => { navigate(routeToTask(id, { ...scope, projectPublicId: project })) }}
        onViewChange={(nextView) => {
          const next = new URLSearchParams(search)
          next.delete('taskId')
          if (nextView === 'board') next.delete('view')
          else next.set('view', nextView)
          navigate(`${base}${next.size ? `?${next}` : ''}`)
        }}
      />
      <TaskerToaster />
    </div>
  )
}
