import { IconFolder } from '@tabler/icons-react'

import { projectLibraryRoute } from '@/lib/app-routes'
import type { WorkspaceSearchContext, WorkspaceSearchItem } from '@/lib/search/search-providers'

export function buildProjectSearchItems(context: WorkspaceSearchContext): WorkspaceSearchItem[] {
  return (context.projects ?? []).slice(0, 12).map((project) => ({
    group: 'Projects',
    href: projectLibraryRoute({
      organizationPublicId: context.organizationPublicId,
      projectPublicId: project.project_id,
    }),
    icon: IconFolder,
    id: `project-${project.project_id}`,
    keywords: `project organization scope library ${project.name} ${project.description} ${project.goals}`,
    label: project.name,
    subtitle: project.goals || project.description || 'Organization project',
  }))
}
