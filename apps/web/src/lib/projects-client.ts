import {
  pdoFetch,
  pdoJson,
  PdoApiError,
  structuredErrorMessage,
} from '@/lib/pdo-api'
import {
  getConversation,
  listRecentConversations,
  type ConversationSummary,
} from '@/lib/home-start-api'
import { fetchUserAccount } from '@/lib/user-api'

export type ProjectCreateInput = {
  description: string
  expected_operation: ProjectFolderExecutableOperation
  expected_project_id?: string
  goals: string
  local_path: string
  name: string
  plan_token: string
}

export type ProjectFolderPlanOperation =
  | 'create'
  | 'open'
  | 'reconnect'
  | 'initialize'
  | 'repair'
  | 'adopt'
  | 'blocked'

export type ProjectFolderExecutableOperation = Exclude<ProjectFolderPlanOperation, 'blocked'>

export type ProjectFolderResultOperation =
  | 'created'
  | 'opened'
  | 'reconnected'
  | 'initialized'
  | 'repaired'
  | 'adopted'

export type ProjectFolderPlan = {
  allowed: boolean
  message: string
  operation: ProjectFolderPlanOperation
  pdo: {
    error_code: string | null
    organization_public_id: string | null
    project_public_id: string | null
    status: 'ready' | 'uninitialized' | 'invalid'
  }
  plan_token: string
  previous_path: string | null
  project: {
    name: string
    project_id: string
    status: string
  } | null
  reason_code: string | null
  restore_access: boolean
  schema_version: 1
  selected_path: string
}

export type ProjectFolderPlanInput = {
  expected_project_id?: string
  local_path: string
}

export type ProjectPdoState = {
  agent_count: number
  error_code: string | null
  initialized: boolean
  schema_version: number | string | null
  status: 'ready' | 'uninitialized' | 'invalid' | 'unattached' | 'unavailable'
}

export type Project = {
  /** Project-scoped agent count when the API provides it; absent until contract ships. */
  agent_count?: number | null
  archived_at: string | null
  asset_count: number
  chat_count: number
  created_at: string
  description: string
  goals: string
  id: string
  is_default: boolean
  /** Absolute host working folder when attached; absent until project-bound path ships. */
  local_path?: string | null
  working_location?: 'cloud' | 'computer' | 'unassigned' | null
  membership_role: 'owner' | 'editor' | 'viewer' | null
  name: string
  project_id: string
  pdo?: ProjectPdoState | null
  sort_order: number
  status: string
  updated_at: string
}

export function projectLocationLabel(project: Project) {
  if (project.working_location === 'cloud') {
    const folderStatus = project.pdo?.status
    return folderStatus && folderStatus !== 'unattached' ? 'Both' : 'Cloud'
  }
  return project.working_location === 'computer' ? 'Local' : 'Unassigned'
}

export type CloudProjectCreateInput = Pick<ProjectCreateInput, 'name' | 'description' | 'goals'>

export type ProjectRoomResponse = Project & {
  initial_room: {
    session_hash?: string
    url: string
  }
  pdo: ProjectPdoState
}

export type ProjectCreateResponse = ProjectRoomResponse & {
  access_restored: boolean
  operation: ProjectFolderResultOperation
  repository_continuity: {
    current_path: string
    preserved: boolean
    previous_path: string | null
  }
}

export type ProjectList = {
  items: Project[]
}

function encodeSegment(value: string) {
  return encodeURIComponent(value)
}

function organizationProjectsApiPath(organizationPublicId: string, suffix = '') {
  return `/api/o/${encodeSegment(organizationPublicId)}/projects${suffix}`
}

function isAttachedProjectRoom(conversation: ConversationSummary) {
  return conversation.git_provider === 'local' && Boolean(conversation.selected_repository)
}

export async function requireAttachedProjectRoom(
  organizationPublicId: string,
  projectPublicId: string,
  sessionHash: string,
) {
  const conversation = await getConversation(sessionHash, {
    organizationPublicId,
    projectPublicId,
  })
  if (!isAttachedProjectRoom(conversation)) {
    throw new PdoApiError(
      'The requested project room is not attached to its local repository.',
      404,
    )
  }
  return conversation
}

export function listProjects(organizationPublicId: string) {
  return pdoJson<ProjectList>(organizationProjectsApiPath(organizationPublicId))
}

export function createCloudProject(organizationPublicId: string, payload: CloudProjectCreateInput) {
  return pdoJson<Pick<Project, 'project_id'>>(organizationProjectsApiPath(organizationPublicId, '/cloud'), {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function createProject(
  organizationPublicId: string,
  payload: ProjectCreateInput,
) {
  return pdoJson<ProjectCreateResponse>(organizationProjectsApiPath(organizationPublicId), {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function planProjectFolder(
  organizationPublicId: string,
  payload: ProjectFolderPlanInput,
) {
  return pdoJson<ProjectFolderPlan>(
    organizationProjectsApiPath(organizationPublicId, '/folder-plan'),
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
}

export function executeProjectFolderPlan(
  organizationPublicId: string,
  payload: ProjectCreateInput & {
    expected_operation: ProjectFolderExecutableOperation
    plan_token: string
  },
) {
  return createProject(organizationPublicId, payload)
}

export function initializeProject(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<ProjectCreateResponse>(
    organizationProjectsApiPath(
      organizationPublicId,
      `/${encodeSegment(projectPublicId)}/initialize`,
    ),
    { method: 'POST' },
  )
}

/** Resolve an existing project's room without re-running host initialization. */
export async function openProjectRoom(
  organizationPublicId: string,
  project: Project,
  { canInitialize }: { canInitialize: boolean },
): Promise<ProjectRoomResponse> {
  const pdo = project.pdo
  if (pdo?.status === 'unattached') {
    throw new PdoApiError(
      'Select a local folder for this project before opening it.',
      409,
    )
  }
  if (pdo?.status === 'unavailable') {
    throw new PdoApiError(
      'Locate the existing folder for this project before opening it.',
      409,
    )
  }
  if (pdo?.status === 'invalid') {
    throw new PdoApiError(
      'The attached project folder needs attention before it can be opened.',
      409,
    )
  }
  if (pdo?.status === 'ready') {
    const account = await fetchUserAccount()
    const activeRoomCandidate =
      account.organization?.public_id === organizationPublicId
      && account.project?.project_id === project.project_id
      && account.chat_session?.project_id === project.project_id
      && account.chat_session.session_hash
      && account.default_route
        ? account.chat_session.session_hash
        : null
    if (activeRoomCandidate) {
      try {
        const activeRoom = await requireAttachedProjectRoom(
          organizationPublicId,
          project.project_id,
          activeRoomCandidate,
        )
        return {
          ...project,
          pdo,
          initial_room: {
            session_hash: activeRoom.id,
            url: activeRoom.url,
          },
        }
      } catch (error) {
        if (!(error instanceof PdoApiError) || error.status !== 404) throw error
      }
    }

    const conversations = await listRecentConversations(40, undefined, {
      organizationPublicId,
      projectPublicId: project.project_id,
    })
    const room = conversations.items.find(isAttachedProjectRoom)
    if (room) {
      return {
        ...project,
        pdo,
        initial_room: { session_hash: room.id, url: room.url },
      }
    }
  }

  if (!canInitialize) {
    throw new PdoApiError(
      pdo?.status === 'ready'
        ? 'This project has no conversation to open. The local runtime must repair its attachment.'
        : 'This project must be initialized by the local runtime.',
      409,
    )
  }

  return initializeProject(organizationPublicId, project.project_id)
}

export async function ensureProjectInitialized(
  organizationPublicId: string,
  projectPublicId: string,
) {
  const response = await pdoFetch(
    organizationProjectsApiPath(
      organizationPublicId,
      `/${encodeSegment(projectPublicId)}/initialize`,
    ),
    {
      method: 'POST',
      headers: { Prefer: 'return=minimal' },
    },
  )
  if (response.ok) return

  const payload = await response.json().catch(() => null) as unknown
  const detail =
    payload && typeof payload === 'object' && 'detail' in payload
      ? (payload as { detail: unknown }).detail
      : payload
  throw new PdoApiError(
    structuredErrorMessage(detail) ?? `Request failed with ${response.status}`,
    response.status,
  )
}

export function renameProject(
  organizationPublicId: string,
  projectPublicId: string,
  payload: { name: string },
) {
  return pdoJson<Project>(
    organizationProjectsApiPath(
      organizationPublicId,
      `/${encodeSegment(projectPublicId)}`,
    ),
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  )
}

export function deleteProject(organizationPublicId: string, projectPublicId: string) {
  return pdoJson<void>(
    organizationProjectsApiPath(
      organizationPublicId,
      `/${encodeSegment(projectPublicId)}`,
    ),
    { method: 'DELETE' },
  )
}
