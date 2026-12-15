import { IconFileDescription } from '@tabler/icons-react'

import { projectLibraryRoute } from '@/lib/app-routes'
import type { WorkspaceSearchContext, WorkspaceSearchItem } from '@/lib/search/search-providers'

export function buildLibrarySearchItems(context: WorkspaceSearchContext): WorkspaceSearchItem[] {
  const projectById = new Map(
    (context.projects ?? []).map((project) => [project.project_id, project]),
  )

  return (context.libraryAssets ?? []).slice(0, 12).map((asset) => {
    const projectPublicId = asset.project_id ?? context.projectPublicId
    const project = projectById.get(projectPublicId)
    const projectLabel = project?.name ?? (asset.project_id ? 'Project files' : 'Unscoped')
    const isArtifact =
      asset.source_type === 'chat_artifact' || asset.source_type === 'generated_artifact'
    const category = isArtifact ? 'artifacts' : 'files'
    const categoryLabel = isArtifact ? 'Chat Artifact' : 'File'

    return {
      group: 'Files',
      href: projectLibraryRoute({
        category,
        organizationPublicId: context.organizationPublicId,
        projectPublicId,
      }),
      icon: IconFileDescription,
      id: `library-${asset.id}`,
      keywords: `files library asset ${categoryLabel} ${asset.filename} ${asset.mime_type} ${projectLabel} ${asset.source_chat_session_title ?? ''}`,
      label: asset.filename,
      subtitle: `${categoryLabel} / ${projectLabel} / ${asset.mime_type}`,
    }
  })
}
