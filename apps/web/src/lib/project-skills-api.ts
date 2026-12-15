/**
 * Project Skill Hub API client.
 *
 * Shape mirrors the project-private skill surface adapted from OpenAgents'
 * WorkspaceSkill catalogue (Apache-2.0, pinned in
 * apps/web/third-party/openagents/project-skills.json): a skill, its version
 * chain, and per-agent installations. Public registry, namespaces, forks and
 * publishing are intentionally absent.
 */
import { pdoJson } from '@/lib/pdo-api'

export type ProjectSkillStatus = 'active' | 'archived'

export type ProjectSkillVersion = {
  id: string
  project_skill_id: string
  version_seq: number
  version: string
  package_type: string
  content: string
  content_sha256: string
  frontmatter: Record<string, unknown>
  changelog: string
  created_by_user_id: string
  created_at: string
}

export type ProjectSkill = {
  id: string
  organization_id: string
  project_id: string
  slug: string
  name: string
  summary: string
  category: string
  tags: string[]
  status: ProjectSkillStatus
  latest_version_id: string | null
  latest_version: ProjectSkillVersion | null
  created_by_user_id: string
  created_at: string
  updated_at: string
}

export type ProjectSkillInstallation = {
  id: string
  project_skill_id: string
  skill_version_id: string | null
  agent_definition_id: string
  agent_public_id: string
  state: string
  installed_by_user_id: string | null
  installed_at: string | null
}

export type ProjectSkillDetail = ProjectSkill & {
  installations: ProjectSkillInstallation[]
}

export type ProjectSkillListResponse = {
  items: ProjectSkill[]
  limit: number
  offset: number
}

export type ProjectSkillVersionListResponse = {
  items: ProjectSkillVersion[]
}

export type CreateProjectSkillInput = {
  name: string
  slug?: string | null
  summary?: string
  category?: string
  tags?: string[]
  content?: string | null
  version?: string | null
  changelog?: string
}

export type UpdateProjectSkillInput = {
  name?: string
  summary?: string
  category?: string
  tags?: string[]
  status?: ProjectSkillStatus
}

export type CreateProjectSkillVersionInput = {
  content: string
  version?: string | null
  changelog?: string
}

function requiredPublicId(value: string, label: string) {
  const normalized = value.trim()
  if (!normalized) {
    throw new Error(`${label} is required for project skills`)
  }
  return normalized
}

function projectSkillsPath(
  organizationPublicId: string,
  projectPublicId: string,
  suffix = '',
) {
  const organizationId = requiredPublicId(
    organizationPublicId,
    'organizationPublicId',
  )
  const projectId = requiredPublicId(projectPublicId, 'projectPublicId')
  return `/api/o/${encodeURIComponent(organizationId)}/projects/${encodeURIComponent(
    projectId,
  )}/skills${suffix}`
}

function jsonInit(method: 'POST' | 'PATCH', body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export async function listProjectSkills(
  organizationPublicId: string,
  projectPublicId: string,
  options: { search?: string; category?: string; limit?: number; offset?: number } = {},
) {
  const query = new URLSearchParams()
  if (options.search?.trim()) query.set('search', options.search.trim())
  if (options.category?.trim()) query.set('category', options.category.trim())
  if (options.limit !== undefined) query.set('limit', String(options.limit))
  if (options.offset !== undefined) query.set('offset', String(options.offset))
  const suffix = query.size > 0 ? `?${query.toString()}` : ''
  return pdoJson<ProjectSkillListResponse>(
    projectSkillsPath(organizationPublicId, projectPublicId, suffix),
  )
}

export async function getProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return pdoJson<ProjectSkillDetail>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}`,
    ),
  )
}

export async function createProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  input: CreateProjectSkillInput,
) {
  return pdoJson<ProjectSkill>(
    projectSkillsPath(organizationPublicId, projectPublicId),
    jsonInit('POST', input),
  )
}

export async function updateProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
  input: UpdateProjectSkillInput,
) {
  return pdoJson<ProjectSkill>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}`,
    ),
    jsonInit('PATCH', input),
  )
}

export async function archiveProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return pdoJson<ProjectSkill>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}`,
    ),
    { method: 'DELETE' },
  )
}

export async function listProjectSkillVersions(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return pdoJson<ProjectSkillVersionListResponse>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}/versions`,
    ),
  )
}

export async function createProjectSkillVersion(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
  input: CreateProjectSkillVersionInput,
) {
  return pdoJson<ProjectSkillVersion>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}/versions`,
    ),
    jsonInit('POST', input),
  )
}

export async function installProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
  input: { agent_public_id: string; version_id?: string | null },
) {
  return pdoJson<ProjectSkillInstallation>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}/install`,
    ),
    jsonInit('POST', input),
  )
}

export async function uninstallProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
  agentPublicId: string,
) {
  return pdoJson<{ removed: boolean }>(
    projectSkillsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(skillId)}/install/${encodeURIComponent(agentPublicId)}`,
    ),
    { method: 'DELETE' },
  )
}
