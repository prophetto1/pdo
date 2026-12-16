import { useMemo } from 'react'
import { matchPath, useLocation, useParams } from 'react-router'

import { LocalRuntimeHeaderSlot } from '@/components/local-runtime/LocalRuntimeHeaderSlot'
import { useProjectNavigationContext } from '@/components/layout/PdoContextSidebar'
import { PdoWorkspaceRouteTabs, usePdoWorkspaceTabs } from '@/components/layout/PdoWorkspaceRouteTabs'
import { SignedInRailAccountFooter } from '@/components/workbench/RailAccountFooter'
import { APP_ROUTES, ORGANIZATION_PROJECT_ROUTE_PATTERNS as PROJECT } from '@/lib/app-routes'

type TitleEntry = readonly [pattern: string, title: string, ownsPageTitle?: boolean]

const titles: ReadonlyArray<TitleEntry> = [
  [PROJECT.settings, 'Organization settings'],
  [PROJECT.projectSettings, 'Project settings'],
  [PROJECT.projectFiles, 'Project Files', true],
  [PROJECT.library, 'File Explorer', true],
  [APP_ROUTES.library, 'File Explorer'],
  [PROJECT.routines, 'Routines', true],
  [PROJECT.issues, 'Issues', true],
  [PROJECT.tasks, 'Tasks'],
  [PROJECT.knowledge, 'Knowledge', true],
  [PROJECT.skills, 'Skills', true],
  [PROJECT.agents, 'Agents'],
  [PROJECT.organizationAgents, 'Agents'],
  [APP_ROUTES.agents, 'Agents'],
  [PROJECT.session, 'Threads'],
  [PROJECT.recent, 'Threads', true],
  [PROJECT.projects, 'Projects'],
  [APP_ROUTES.projects, 'Projects'],
  [PROJECT.home, 'Home'],
  [APP_ROUTES.home, 'Home'],
  [APP_ROUTES.account, 'Account'],
  [APP_ROUTES.localEnvironment, 'Local environment'],
]

export function PdoPrimaryHeader() {
  const { pathname } = useLocation()
  const { organizationPublicId, projectPublicId } = useParams()
  const scope = useMemo(
    () => ({
      organizationPublicId: organizationPublicId?.trim() ?? '',
      projectPublicId: projectPublicId?.trim() ?? '',
    }),
    [organizationPublicId, projectPublicId],
  )
  const matched = titles.find(([pattern]) => matchPath({ path: pattern, end: false }, pathname))
  const title = matched?.[1] ?? 'Workspace'
  const ownsPageTitle = matched?.[2] === true
  const { label } = useProjectNavigationContext(scope)
  const tabs = usePdoWorkspaceTabs()

  return (
    <header className="pdo-primary-header min-w-0 shrink-0" data-pdo-content-header>
      {tabs ? <PdoWorkspaceRouteTabs tabs={tabs} projectName={label} ownsPageTitle={ownsPageTitle} /> : <div className="pdo-primary-tab">
        {ownsPageTitle ? (
          <h1 className="flex min-w-0 items-baseline gap-1.5">
            <span className="max-w-[45%] truncate text-muted-foreground">{label}</span>
            <span aria-hidden="true" className="text-muted-foreground">/</span>
            <span className="min-w-0 truncate">{title}</span>
          </h1>
        ) : (
          <span className="min-w-0 truncate">{title}</span>
        )}
      </div>}
      <div className="pdo-primary-actions flex items-center justify-end gap-2">
        <LocalRuntimeHeaderSlot />
        <SignedInRailAccountFooter expanded={false} placement="topbar" />
      </div>
    </header>
  )
}
