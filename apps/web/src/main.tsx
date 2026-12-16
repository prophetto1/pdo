import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  createBrowserRouter,
  Navigate,
  RouterProvider,
  useLocation,
  useParams,
  useRouteError,
} from 'react-router'
import { MutationCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { AuthProvider, useAuth } from '@/components/auth/AuthProvider'
import { AppShellRailStateProvider } from '@/components/layout/AppShellRailStateProvider'
import { PdoWorkspaceTabsOutlet } from '@/components/layout/PdoWorkspaceRouteTabs'
import { AppThemeProvider } from '@/components/theme/AppThemeProvider'
import { RequireAuth } from '@/components/auth/RequireAuth'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import RecentConversationsPage from './routes/recent-conversations'
import HomePage from './routes/home'
import LocalEnvironmentPage from './routes/local-environment'
import LandingPage from './routes/landing'
import BoardRulesVisualPage from './routes/board-rules-visual'
import LoginPage from './routes/login'
import RecoverPasswordPage from './routes/recover-password'
import AccountPage from './routes/account'
import SignupPage from './routes/signup'
import AuthCompletePage from './routes/auth-complete'
import WorkbenchPage from './routes/workbench'
import LibraryPage from './routes/library'
import ProjectFilesPage from './routes/project-files'
import ProjectSkillsPage from './routes/skills'
import ProjectRoutinesPage from './routes/routines'
import ProjectIssuesPage from './routes/issues'
import ProjectTasksPage from './routes/tasks'
import ProjectKnowledgePage from './routes/knowledge'
import ProjectsPage from './routes/projects'
import { ProjectRepositoriesPage } from './routes/workspace-unavailable'
import AgentsRosterPage from './routes/agents'
import AgentDetailPage from './routes/agent-detail'
import AgentCreatePage from './routes/agents-new'
import AdminAiRootPage from './routes/admin-ai-root'
import { AdminAiRouteErrorPage } from './routes/admin-ai-route-error'
import {
  AdminAiCatalogPage,
  AdminAiHarnessesPage,
  AdminAiOverviewPage,
  AdminAiServiceRolesPage,
  AdminAiVoiceLibraryPage,
} from './routes/admin-ai-pages'
import { LegacyOrganizationSettingsRedirect } from './routes/legacy-organization-settings-redirect'
import { OrganizationSettingsPage, ProjectSettingsPage } from './routes/scoped-settings'
import HqControlTowerDesignPage from './routes/hq-control-tower-design'
import {
  APP_ROUTES,
  LEGACY_WORKSPACE_ROUTE_PATTERNS,
  ORGANIZATION_PROJECT_ROUTE_PATTERNS,
  projectAgentCreateRoute,
  projectAgentDetailRoute,
  projectAgentsRoute,
  projectLibraryNewRoute,
  projectLibraryRoute,
  organizationProjectCreateRoute,
  organizationProjectsRoute,
  projectRecentRoute,
  projectRepositoriesRoute,
  projectChatRoute,
  projectSessionRoute,
} from '@/lib/app-routes'
import {
  WORKSPACE_SEARCH_OPEN_PARAM,
} from '@/hooks/use-workspace-search'
import { QUERY_POLICY } from '@/lib/query-policy'
import { Toaster } from '@/components/ui/toast'
import { notify } from '@/lib/notify'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'
import { ADMIN_AI_ROUTE_SEGMENTS, ADMIN_AI_ROUTES } from '@/lib/admin-ai-routes'
import type { UserAccount } from '@/lib/user-api'
import { legacyHomeDestination } from '@/lib/home-route-compat'
import './styles.css'

function ProjectRootRedirect() {
  const { organizationPublicId, projectPublicId } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  if (!organizationPublicId || !projectPublicId) {
    return <OrganizationProjectContextRequiredPage />
  }
  return (
    <Navigate
      replace
      to={projectLibraryRoute({ organizationPublicId, projectPublicId })}
    />
  )
}

function WorkbenchRouteError() {
  const routeError = useRouteError()
  const message =
    routeError instanceof Error
      ? routeError.message
      : 'The workbench hit a render error.'

  return (
    <AlertDialog open onOpenChange={() => undefined}>
      <AlertDialogContent data-workbench-status="error">
        <AlertDialogHeader>
          <AlertDialogTitle>Workbench error</AlertDialogTitle>
          <AlertDialogDescription>
            The workbench could not render. {message}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel onClick={() => window.location.assign(APP_ROUTES.home)}>
            Go home
          </AlertDialogCancel>
          <AlertDialogAction onClick={() => window.location.reload()}>
            Reload
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function OrganizationProjectContextRequiredPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-background p-6 text-foreground">
      <section className="w-full max-w-md rounded-lg border border-border bg-card p-5 shadow-sm">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          Organization and project required
        </p>
        <h1 className="mt-2 text-lg font-semibold">No project context is available.</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          Project routes require public organization and project ids from the authenticated account.
        </p>
        <div className="mt-4 flex gap-2">
          <Button asChild type="button" variant="outline">
            <a href={APP_ROUTES.home}>Go home</a>
          </Button>
        </div>
      </section>
    </main>
  )
}

type OrganizationRouteScope = { organizationPublicId: string }
type ProjectRouteScope = OrganizationRouteScope & { projectPublicId: string }
type OrganizationRouteBuilder = (input: OrganizationRouteScope) => string
type ProjectRouteBuilder = (input: ProjectRouteScope) => string

function currentOrganizationScope(account?: UserAccount): OrganizationRouteScope | null {
  const organizationPublicId = account?.organization?.public_id?.trim()
  return organizationPublicId ? { organizationPublicId } : null
}

function currentProjectScope(account?: UserAccount): ProjectRouteScope | null {
  const organizationPublicId = account?.organization?.public_id?.trim()
  const projectPublicId = account?.project?.project_id?.trim()
  return organizationPublicId && projectPublicId
    ? { organizationPublicId, projectPublicId }
    : null
}

function scopedOrganizationParam(value: string | undefined) {
  return value?.trim() || null
}

function projectScopeForOrganization(
  account: UserAccount | undefined,
  requestedOrganizationPublicId?: string,
): ProjectRouteScope | null {
  const scope = currentProjectScope(account)
  const requested = scopedOrganizationParam(requestedOrganizationPublicId)
  if (!scope) return null
  if (
    requested
    && canonicalOrganizationPublicId(requested)
      !== canonicalOrganizationPublicId(scope.organizationPublicId)
  ) {
    return null
  }
  return requested ? { ...scope, organizationPublicId: requested } : scope
}

function withSearch(path: string, search: string) {
  return search ? `${path}${search}` : path
}

function LegacyChatSessionRedirect() {
  const { account } = useAuth()
  const { search } = useLocation()
  const { organizationPublicId, sessionHash } = useParams<{
    organizationPublicId?: string
    sessionHash?: string
  }>()

  const scope = projectScopeForOrganization(account, organizationPublicId)
  if (!sessionHash) {
    return <Navigate replace to={APP_ROUTES.home} />
  }
  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={withSearch(projectChatRoute({ ...scope, sessionHash }), search)}
    />
  )
}

/** Preserve the organization/project/session embedded in project-scoped legacy URLs. */
function ProjectSessionChatRedirect() {
  const { search } = useLocation()
  const {
    organizationPublicId,
    projectPublicId,
    sessionHash,
  } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
    sessionHash?: string
  }>()

  const organization = organizationPublicId?.trim()
  const project = projectPublicId?.trim()
  const session = sessionHash?.trim()
  if (!organization || !project || !session) {
    return <Navigate replace to={APP_ROUTES.home} />
  }

  return (
    <Navigate
      replace
      to={withSearch(
        projectSessionRoute({
          organizationPublicId: organization,
          projectPublicId: project,
          sessionHash: session,
        }),
        search,
      )}
    />
  )
}

function LegacyAccountProjectRouteRedirect({ routeFor }: { routeFor: ProjectRouteBuilder }) {
  const { account } = useAuth()
  const { search } = useLocation()
  const scope = currentProjectScope(account)

  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return <Navigate replace to={withSearch(routeFor(scope), search)} />
}

function LegacyAccountOrganizationRouteRedirect({
  routeFor,
}: {
  routeFor: OrganizationRouteBuilder
}) {
  const { account } = useAuth()
  const { search } = useLocation()
  const scope = currentOrganizationScope(account)

  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return <Navigate replace to={withSearch(routeFor(scope), search)} />
}

function LegacyHomeRedirect() {
  const { account } = useAuth()
  const { search } = useLocation()
  const scope = currentOrganizationScope(account)

  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={legacyHomeDestination({
        organizationPublicId: scope.organizationPublicId,
        search,
      })}
    />
  )
}

function LegacyWorkspaceProjectRouteRedirect({
  routeFor,
}: {
  routeFor: ProjectRouteBuilder
}) {
  const { account } = useAuth()
  const { organizationPublicId } = useParams<{ organizationPublicId?: string }>()
  const { search } = useLocation()
  const scope = projectScopeForOrganization(account, organizationPublicId)

  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return <Navigate replace to={withSearch(routeFor(scope), search)} />
}

function LegacyWorkspaceOrganizationRouteRedirect({
  routeFor,
}: {
  routeFor: OrganizationRouteBuilder
}) {
  const { account } = useAuth()
  const { organizationPublicId } = useParams<{ organizationPublicId?: string }>()
  const { search } = useLocation()
  const accountScope = currentOrganizationScope(account)
  const requested = scopedOrganizationParam(organizationPublicId)
  const matches = Boolean(
    accountScope
    && requested
    && canonicalOrganizationPublicId(accountScope.organizationPublicId)
      === canonicalOrganizationPublicId(requested),
  )

  if (!accountScope || !requested || !matches) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={withSearch(routeFor({ organizationPublicId: requested }), search)}
    />
  )
}

function CanonicalProjectRouteRedirect({ routeFor }: { routeFor: ProjectRouteBuilder }) {
  const { organizationPublicId, projectPublicId } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  const { search } = useLocation()
  const organizationId = scopedOrganizationParam(organizationPublicId)
  const projectId = projectPublicId?.trim()

  if (!organizationId || !projectId) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={withSearch(
        routeFor({ organizationPublicId: organizationId, projectPublicId: projectId }),
        search,
      )}
    />
  )
}

function LegacyAgentDetailRedirect() {
  const { account } = useAuth()
  const { agentPublicId, organizationPublicId } = useParams<{
    agentPublicId?: string
    organizationPublicId?: string
  }>()
  const { search } = useLocation()
  const scope = projectScopeForOrganization(account, organizationPublicId)

  if (!agentPublicId) {
    return <Navigate replace to={APP_ROUTES.home} />
  }
  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={withSearch(
        projectAgentDetailRoute({
          ...scope,
          agentPublicId,
        }),
        search
      )}
    />
  )
}

function LegacySearchRedirect() {
  const { account } = useAuth()
  const { organizationPublicId } = useParams<{ organizationPublicId?: string }>()
  const { search } = useLocation()
  const scope = projectScopeForOrganization(account, organizationPublicId)
  const params = new URLSearchParams(search)
  params.set(WORKSPACE_SEARCH_OPEN_PARAM, '1')

  if (!scope) {
    return <OrganizationProjectContextRequiredPage />
  }

  return (
    <Navigate
      replace
      to={withSearch(
        projectRecentRoute(scope),
        `?${params.toString()}`,
      )}
    />
  )
}

const router = createBrowserRouter([
  // Public landing and authentication routes.
  { path: '/', element: <LandingPage /> },
  { path: APP_ROUTES.login, element: <LoginPage /> },
  { path: APP_ROUTES.recoverPassword, element: <RecoverPasswordPage /> },
  { path: APP_ROUTES.signup, element: <SignupPage /> },
  { path: APP_ROUTES.authComplete, element: <AuthCompletePage /> },
  // Locked route law names /signup; keep /register as a redirect alias only.
  { path: '/register', element: <Navigate to={APP_ROUTES.login} replace /> },
  // Public control-tower design surface (demo states; no auth).
  { path: '/__design/hq-control-tower', element: <HqControlTowerDesignPage /> },
  // Everything below requires a server-validated auth session (login or OAuth).
  {
    element: <RequireAuth />,
    children: [
      { path: APP_ROUTES.account, element: <AccountPage /> },
      { path: APP_ROUTES.home, element: <LegacyHomeRedirect /> },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.home,
        element: <LegacyWorkspaceOrganizationRouteRedirect routeFor={organizationProjectsRoute} />,
        errorElement: <WorkbenchRouteError />,
      },
      { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.organizationAgents, element: <HomePage destination="agents" />, errorElement: <WorkbenchRouteError /> },
      { path: APP_ROUTES.localEnvironment, element: <LocalEnvironmentPage /> },
      { path: APP_ROUTES.search, element: <LegacySearchRedirect /> },
      { path: APP_ROUTES.organizationUnavailable, element: <OrganizationProjectContextRequiredPage /> },
      { path: APP_ROUTES.agents, element: <LegacyAccountProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: APP_ROUTES.agentsNew, element: <LegacyAccountProjectRouteRedirect routeFor={projectAgentCreateRoute} /> },
      { path: `${APP_ROUTES.agents}/:agentPublicId`, element: <LegacyAgentDetailRedirect /> },
      { path: APP_ROUTES.library, element: <LegacyAccountProjectRouteRedirect routeFor={projectLibraryRoute} /> },
      { path: APP_ROUTES.libraryNew, element: <LegacyAccountProjectRouteRedirect routeFor={projectLibraryNewRoute} /> },
      { path: APP_ROUTES.libraryFileStores, element: <LegacyAccountProjectRouteRedirect routeFor={projectLibraryRoute} /> },
      { path: APP_ROUTES.projects, element: <LegacyAccountOrganizationRouteRedirect routeFor={organizationProjectsRoute} /> },
      { path: APP_ROUTES.projectsNew, element: <LegacyAccountOrganizationRouteRedirect routeFor={organizationProjectCreateRoute} /> },
      { path: APP_ROUTES.recent, element: <LegacyAccountProjectRouteRedirect routeFor={projectRecentRoute} /> },
      { path: '/w/:organizationPublicId/search', element: <LegacySearchRedirect /> },
      // Retired scaffold surfaces — keep soft redirects so old bookmarks land on Agents.
      { path: '/integrations', element: <LegacyAccountProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: '/knowledge-bases', element: <LegacyAccountProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: '/library/knowledge-bases', element: <LegacyAccountProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: '/w/:organizationPublicId/integrations', element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: '/w/:organizationPublicId/knowledge-bases', element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: '/w/:organizationPublicId/library/knowledge-bases', element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.agentsNew, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectAgentCreateRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.agentDetail, element: <LegacyAgentDetailRedirect /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.agents, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectAgentsRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.libraryNew, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectLibraryNewRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.libraryFileStores, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectLibraryRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.library, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectLibraryRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.projectsNew, element: <LegacyWorkspaceOrganizationRouteRedirect routeFor={organizationProjectCreateRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.projects, element: <LegacyWorkspaceOrganizationRouteRedirect routeFor={organizationProjectsRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.recent, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectRecentRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.repositories, element: <LegacyWorkspaceProjectRouteRedirect routeFor={projectRepositoriesRoute} /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.chat, element: <LegacyChatSessionRedirect /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.chatShort, element: <LegacyChatSessionRedirect /> },
      { path: LEGACY_WORKSPACE_ROUTE_PATTERNS.session, element: <LegacyChatSessionRedirect /> },
      {
        element: <PdoWorkspaceTabsOutlet />,
        children: [
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projectRoot, element: <ProjectRootRedirect />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.agents, element: <AgentsRosterPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.agentsNew, element: <AgentCreatePage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.agentDetail, element: <AgentDetailPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.library, element: <LibraryPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.libraryNew, element: <LibraryPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.libraryFileStores, element: <CanonicalProjectRouteRedirect routeFor={projectLibraryRoute} /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projectFiles, element: <ProjectFilesPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.skills, element: <ProjectSkillsPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.routines, element: <ProjectRoutinesPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projectSettings, element: <ProjectSettingsPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.issues, element: <ProjectIssuesPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.tasks, element: <ProjectTasksPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.task, element: <ProjectTasksPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.knowledge, element: <ProjectKnowledgePage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.repositories, element: <ProjectRepositoriesPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.recent, element: <RecentConversationsPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.legacyChat, element: <ProjectSessionChatRedirect /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.session, element: <ProjectSessionChatRedirect /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.sessionChat, element: <WorkbenchPage />, errorElement: <WorkbenchRouteError /> },
          { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.sessionActivity, element: <WorkbenchPage />, errorElement: <WorkbenchRouteError /> },
        ],
      },
      { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projects, element: <ProjectsPage />, errorElement: <WorkbenchRouteError /> },
      { path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projectsNew, element: <ProjectsPage initialCreateOpen />, errorElement: <WorkbenchRouteError /> },
      {
        path: ADMIN_AI_ROUTES.root,
        element: <AdminAiRootPage />,
        errorElement: <AdminAiRouteErrorPage />,
        children: [
          { index: true, element: <Navigate replace to={ADMIN_AI_ROUTES.overview} /> },
          {
            path: ADMIN_AI_ROUTE_SEGMENTS.ai,
            children: [
              { index: true, element: <Navigate replace to={ADMIN_AI_ROUTES.overview} /> },
              { path: ADMIN_AI_ROUTE_SEGMENTS.overview, element: <AdminAiOverviewPage /> },
              { path: ADMIN_AI_ROUTE_SEGMENTS.catalog, element: <AdminAiCatalogPage /> },
              { path: ADMIN_AI_ROUTE_SEGMENTS.harnesses, element: <AdminAiHarnessesPage /> },
              { path: ADMIN_AI_ROUTE_SEGMENTS.serviceRoles, element: <AdminAiServiceRolesPage /> },
              { path: ADMIN_AI_ROUTE_SEGMENTS.voiceLibrary, element: <AdminAiVoiceLibraryPage /> },
            ],
          },
        ],
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settings,
        element: <OrganizationSettingsPage />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsOverview,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.overview} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsAiCatalog,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.catalog} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsHarnesses,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.harnesses} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsProviders,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.catalog} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsModels,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.catalog} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsServiceRoles,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.serviceRoles} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsVoice,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.voiceLibrary} />,
      },
      {
        path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsVoiceLibrary,
        element: <LegacyOrganizationSettingsRedirect to={ADMIN_AI_ROUTES.voiceLibrary} />,
      },
      { path: APP_ROUTES.workbenchHelper, element: <WorkbenchPage />, errorElement: <WorkbenchRouteError /> },
      // Legacy bare chat URL — carries no workspace/session, so it matched no route and 404'd.
      // Redirect to home (start surface), mirroring LegacyChatSessionRedirect's no-session behavior.
      { path: '/workbench/chat', element: <Navigate replace to={APP_ROUTES.home} /> },
      { path: '/workbench/board-rules-visual', element: <BoardRulesVisualPage /> },
    ],
  },
])

const queryClient = new QueryClient({
  mutationCache: new MutationCache({
    onError: (error) =>
      notify.error(error instanceof Error ? error.message : 'Something went wrong'),
  }),
  defaultOptions: {
    queries: {
      ...QUERY_POLICY.default,
      retry: false,
    },
    mutations: {
      retry: false,
    },
  },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <AppThemeProvider>
          <AppShellRailStateProvider>
            <RouterProvider router={router} />
            <Toaster />
          </AppShellRailStateProvider>
        </AppThemeProvider>
      </AuthProvider>
    </QueryClientProvider>
  </StrictMode>,
)
