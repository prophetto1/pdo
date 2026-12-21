import {
  IconDatabase,
  IconFolder,
  IconHistory,
  IconHome,
  IconFiles,
  IconMessage,
  IconRobot,
} from '@tabler/icons-react'

import {
  APP_ROUTES,
  organizationHomeRoute,
  projectAgentsRoute,
  projectLibraryRoute,
  organizationProjectsRoute,
  projectRecentRoute,
  projectRepositoriesRoute,
} from '@/lib/app-routes'
import type { WorkspaceSearchContext, WorkspaceSearchItem } from '@/lib/search/search-providers'

/** Navigate rows mirror the current sidebar and footer destinations. */
export function buildNavigationSearchItems(context: WorkspaceSearchContext): WorkspaceSearchItem[] {
  const { organizationPublicId, projectPublicId } = context
  const projectScope = { organizationPublicId, projectPublicId }

  return [
    {
      id: 'nav-home',
      group: 'Navigate',
      label: 'Home',
      keywords: 'home start new session repository',
      icon: IconHome,
      href: organizationHomeRoute({ organizationPublicId }),
    },
    {
      id: 'nav-recent',
      group: 'Navigate',
      label: 'Recent',
      keywords: 'recent conversations chats sessions history archived',
      icon: IconHistory,
      href: projectRecentRoute(projectScope),
    },
    {
      id: 'nav-agents',
      group: 'Navigate',
      label: 'Agents',
      keywords: 'agents roster identities',
      icon: IconRobot,
      href: projectAgentsRoute(projectScope),
    },
    {
      id: 'nav-library',
      group: 'Navigate',
      label: 'Files',
      keywords: 'files library file stores assets resources',
      icon: IconFiles,
      href: projectLibraryRoute(projectScope),
    },
    {
      id: 'nav-projects',
      group: 'Navigate',
      label: 'Projects',
      keywords: 'projects organize repositories',
      icon: IconFolder,
      href: organizationProjectsRoute({ organizationPublicId }),
    },
    {
      id: 'nav-repositories',
      group: 'Navigate',
      label: 'Repositories',
      keywords: 'repositories git cloud provider branch',
      icon: IconDatabase,
      href: projectRepositoriesRoute(projectScope),
    },
    {
      id: 'nav-new-session',
      group: 'Navigate',
      label: 'New chat',
      keywords: 'new chat session scratch repository start',
      icon: IconMessage,
      href: APP_ROUTES.home,
    },
  ]
}
