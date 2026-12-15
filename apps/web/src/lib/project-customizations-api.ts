import type { AgentCustomizationSection } from '@/lib/agent-customizations-route'
import { pdoJson } from '@/lib/pdo-api'

export type ProjectCustomizationOrigin =
  | 'pdo-agent'
  | 'pdo-project'
  | 'agent-declaration'

export type ProjectCustomizationItem = {
  id: string
  name: string
  description: string
  group: string
  origin: ProjectCustomizationOrigin
  relative_path: string | null
  agent_public_ids: string[]
}

export type ProjectCustomizationSectionSummary = {
  id: AgentCustomizationSection
  label: string
  count: number
  supported: boolean
  can_create: boolean
  can_update: boolean
  can_delete: boolean
  message: string | null
}

export type ProjectCustomizationSectionResponse = ProjectCustomizationSectionSummary & {
  organization_public_id: string
  project_public_id: string
  items: ProjectCustomizationItem[]
}

export type ProjectCustomizationIndexResponse = {
  organization_public_id: string
  project_public_id: string
  sections: ProjectCustomizationSectionSummary[]
}

function requiredPublicId(value: string, label: string) {
  const normalized = value.trim()
  if (!normalized) {
    throw new Error(`${label} is required for project customizations`)
  }
  return normalized
}

function projectCustomizationsPath(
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
  )}/customizations${suffix}`
}

function assertResponseScope(
  response: Pick<
    ProjectCustomizationIndexResponse,
    'organization_public_id' | 'project_public_id'
  >,
  organizationPublicId: string,
  projectPublicId: string,
) {
  if (
    response.organization_public_id !== organizationPublicId ||
    response.project_public_id !== projectPublicId
  ) {
    throw new Error('Project customization response scope does not match the active project')
  }
}

export async function listProjectCustomizationSections(
  organizationPublicId: string,
  projectPublicId: string,
) {
  const response = await pdoJson<ProjectCustomizationIndexResponse>(
    projectCustomizationsPath(organizationPublicId, projectPublicId),
  )
  assertResponseScope(response, organizationPublicId, projectPublicId)
  return response
}

export async function getProjectCustomizationSection(
  organizationPublicId: string,
  projectPublicId: string,
  section: AgentCustomizationSection,
) {
  const response = await pdoJson<ProjectCustomizationSectionResponse>(
    projectCustomizationsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(section)}`,
    ),
  )
  assertResponseScope(response, organizationPublicId, projectPublicId)
  return response
}
