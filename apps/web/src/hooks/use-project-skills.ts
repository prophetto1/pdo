import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  archiveProjectSkill,
  createProjectSkill,
  createProjectSkillVersion,
  getProjectSkill,
  installProjectSkill,
  listProjectSkills,
  listProjectSkillVersions,
  uninstallProjectSkill,
  updateProjectSkill,
  type CreateProjectSkillInput,
  type CreateProjectSkillVersionInput,
  type ProjectSkill,
  type UpdateProjectSkillInput,
} from '@/lib/project-skills-api'

export function projectSkillsQueryKey(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return ['project-skills', organizationPublicId, projectPublicId] as const
}

export function projectSkillQueryKey(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return [...projectSkillsQueryKey(organizationPublicId, projectPublicId), 'detail', skillId] as const
}

export function projectSkillVersionsQueryKey(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return [
    ...projectSkillsQueryKey(organizationPublicId, projectPublicId),
    'versions',
    skillId,
  ] as const
}

/**
 * Project skill catalogue. Search and category are applied server-side by the
 * skill routes, so the query key carries them and the cache stays honest.
 */
export function useProjectSkills(
  organizationPublicId: string,
  projectPublicId: string,
  filters: { search?: string; category?: string } = {},
) {
  const search = filters.search?.trim() ?? ''
  const category = filters.category && filters.category !== 'all' ? filters.category : undefined
  return useQuery({
    queryKey: [
      ...projectSkillsQueryKey(organizationPublicId, projectPublicId),
      'list',
      search,
      category ?? 'all',
    ],
    queryFn: async () => {
      const response = await listProjectSkills(organizationPublicId, projectPublicId, {
        search: search || undefined,
        category,
      })
      return response.items satisfies ProjectSkill[]
    },
    staleTime: 15_000,
  })
}

export function useProjectSkillDetail(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string | null,
) {
  return useQuery({
    queryKey: projectSkillQueryKey(
      organizationPublicId,
      projectPublicId,
      skillId ?? 'none',
    ),
    queryFn: () => getProjectSkill(organizationPublicId, projectPublicId, skillId as string),
    enabled: Boolean(skillId),
    staleTime: 10_000,
  })
}

export function useProjectSkillVersions(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string | null,
) {
  return useQuery({
    queryKey: projectSkillVersionsQueryKey(
      organizationPublicId,
      projectPublicId,
      skillId ?? 'none',
    ),
    queryFn: () =>
      listProjectSkillVersions(organizationPublicId, projectPublicId, skillId as string),
    enabled: Boolean(skillId),
    staleTime: 10_000,
  })
}

function useSkillMutation<TVariables>(
  organizationPublicId: string,
  projectPublicId: string,
  mutationFn: (variables: TVariables) => Promise<unknown>,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn,
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        queryKey: projectSkillsQueryKey(organizationPublicId, projectPublicId),
      })
    },
  })
}

export function useCreateProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return useSkillMutation<CreateProjectSkillInput>(
    organizationPublicId,
    projectPublicId,
    (input) => createProjectSkill(organizationPublicId, projectPublicId, input),
  )
}

export function useUpdateProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return useSkillMutation<UpdateProjectSkillInput>(
    organizationPublicId,
    projectPublicId,
    (input) => updateProjectSkill(organizationPublicId, projectPublicId, skillId, input),
  )
}

export function useArchiveProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return useSkillMutation<void>(organizationPublicId, projectPublicId, () =>
    archiveProjectSkill(organizationPublicId, projectPublicId, skillId),
  )
}

export function useCreateProjectSkillVersion(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return useSkillMutation<CreateProjectSkillVersionInput>(
    organizationPublicId,
    projectPublicId,
    (input) => createProjectSkillVersion(organizationPublicId, projectPublicId, skillId, input),
  )
}

export function useAssignProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return useSkillMutation<{ agent_public_id: string; version_id?: string | null }>(
    organizationPublicId,
    projectPublicId,
    (input) => installProjectSkill(organizationPublicId, projectPublicId, skillId, input),
  )
}

export function useUnassignProjectSkill(
  organizationPublicId: string,
  projectPublicId: string,
  skillId: string,
) {
  return useSkillMutation<string>(organizationPublicId, projectPublicId, (agentPublicId) =>
    uninstallProjectSkill(organizationPublicId, projectPublicId, skillId, agentPublicId),
  )
}

export function projectSkillCategories(skills: ProjectSkill[]): string[] {
  return Array.from(new Set(skills.map((skill) => skill.category))).sort((a, b) =>
    a.localeCompare(b),
  )
}
