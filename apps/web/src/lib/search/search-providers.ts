import type { ComponentType } from 'react'

import type { LibraryAsset } from '@/lib/library-api'
import type { Project } from '@/lib/projects-client'
import type { UserAccount } from '@/lib/user-api'
import type { ConversationSummary } from '@/lib/home-start-api'
import { buildLibrarySearchItems } from '@/lib/search/providers/library'
import { buildNavigationSearchItems } from '@/lib/search/providers/navigation'
import { buildProjectSearchItems } from '@/lib/search/providers/projects'
import { buildSessionSearchItems } from '@/lib/search/providers/sessions'

export type WorkspaceSearchContext = {
  account: UserAccount | undefined
  libraryAssets?: LibraryAsset[]
  projects?: Project[]
  recentConversations?: ConversationSummary[]
  organizationPublicId: string
  projectPublicId: string
}

export type WorkspaceSearchItem = {
  group: string
  href: string
  icon: ComponentType<{ className?: string }>
  id: string
  keywords: string
  label: string
  subtitle?: string
}

export type WorkspaceSearchProvider = {
  id: string
  buildItems: (context: WorkspaceSearchContext) => WorkspaceSearchItem[]
}

/**
 * Search mirrors the product map: rail destinations get Navigate rows; entity
 * providers are registered only for surfaces with a current API contract.
 */
export const WORKSPACE_SEARCH_PROVIDERS: WorkspaceSearchProvider[] = [
  { id: 'navigation', buildItems: buildNavigationSearchItems },
  { id: 'sessions', buildItems: buildSessionSearchItems },
  { id: 'projects', buildItems: buildProjectSearchItems },
  { id: 'library', buildItems: buildLibrarySearchItems },
]

export function buildWorkspaceSearchIndex(context: WorkspaceSearchContext): WorkspaceSearchItem[] {
  return WORKSPACE_SEARCH_PROVIDERS.flatMap((provider) => provider.buildItems(context))
}

export function groupWorkspaceSearchItems(items: WorkspaceSearchItem[]) {
  const groups = new Map<string, WorkspaceSearchItem[]>()

  for (const item of items) {
    const bucket = groups.get(item.group) ?? []
    bucket.push(item)
    groups.set(item.group, bucket)
  }

  return Array.from(groups.entries()).map(([heading, groupItems]) => ({
    heading,
    items: groupItems,
  }))
}
