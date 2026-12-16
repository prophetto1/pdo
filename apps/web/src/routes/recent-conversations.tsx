'use client'

import { Navigate, useLocation, useParams, useSearchParams } from 'react-router'

import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar, useProjectNavigationContext } from '@/components/layout/PdoContextSidebar'
import { ChatHistoryPanel } from '@/components/workbench/ChatHistoryPanel'
import { projectNeedsFolderSelection } from '@/hooks/use-open-project'
import { APP_ROUTES } from '@/lib/app-routes'
import { projectThreadReturn, withProjectThreads } from '@/lib/project-context-navigation'

export default function RecentConversationsPage() {
  const location = useLocation()
  const [search] = useSearchParams()
  const { organizationPublicId = '', projectPublicId = '' } = useParams()
  const scope = { organizationPublicId, projectPublicId }
  const { project } = useProjectNavigationContext(scope)

  if (!organizationPublicId || !projectPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }

  const archived = search.get('view') === 'archived'
  const requestedView = search.get('fileView')
  const fileView = requestedView === 'working-folder' || requestedView === 'images' ? requestedView : null
  const thread = project?.pdo?.status === 'ready' ? projectThreadReturn(scope, location.pathname, location.search) : null
  if (thread && !archived && !fileView) {
    return <Navigate replace to={withProjectThreads(thread)} />
  }

  return (
    <AppShell
      compactThreadsRail
      stageVariant="workbench-columns"
      rail={<PdoContextSidebar scope={scope} page="threads" />}
    >
      <PageFrame pageId="recent" className="h-full min-h-0 overflow-hidden">
        <div className="pdo-thread-workspace flex h-full min-h-0">
          <ChatHistoryPanel key={JSON.stringify([organizationPublicId, projectPublicId, archived])}
            {...scope} archived={archived} fileView={fileView} returnThread={thread} />
          {project && !projectNeedsFolderSelection(project) &&
            <p className="hidden flex-1 place-items-center px-5 text-sm text-muted-foreground md:grid">
              {fileView ? `Choose a thread to open its ${fileView === 'images' ? 'image viewer' : 'working folder'}.`
                : archived ? 'Restore a thread to reopen its conversation.' : 'Choose a thread to open the conversation.'}
            </p>}
        </div>
      </PageFrame>
    </AppShell>
  )
}
