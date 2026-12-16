import { type ReactNode, useEffect, useLayoutEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useNavigationType } from 'react-router'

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
import { Spinner } from '@/components/ui/spinner'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { organizationProjectsRoute, projectLibraryRoute } from '@/lib/app-routes'
import { errorMessage, PdoApiError } from '@/lib/pdo-api'
import {
  ensureProjectInitialized,
  listProjects,
  openProjectRoom,
} from '@/lib/projects-client'
import { activateProjectSession, isActiveProjectChat } from '@/lib/project-session-access'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { type UserAccount } from '@/lib/user-api'

const threadSelectionFreshnessMs = 5_000

export function ProjectInitializationGate({
  children,
  chatHash,
  organizationPublicId,
  projectPublicId,
  sessionHash,
}: {
  children: ReactNode
  chatHash: string | null
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}) {
  const navigate = useNavigate()
  const { state } = useLocation()
  const navigationType = useNavigationType()
  const queryClient = useQueryClient()
  const projectsRoute = organizationProjectsRoute({ organizationPublicId })
  const operatorAccess = usePlatformOperatorAccess()
  const projects = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
    queryFn: () => listProjects(organizationPublicId),
    ...QUERY_POLICY.live,
  })
  const project = projects.data?.items.find(
    (item) => item.project_id === projectPublicId,
  )
  const pdoStatus = project?.pdo?.status
  const isReady = pdoStatus === 'ready'
  const needsInitialization = projects.isSuccess && pdoStatus === 'uninitialized'
  const needsAttachment =
    projects.isSuccess && (pdoStatus === 'unattached' || pdoStatus === 'unavailable')
  const canInitialize = Boolean(operatorAccess.data) && !operatorAccess.isFetching
  const initialize = useQuery({
    queryKey: QUERY_KEYS.projectInitialization(
      organizationPublicId,
      projectPublicId,
    ),
    queryFn: async () => {
      await ensureProjectInitialized(organizationPublicId, projectPublicId)
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
        }),
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.agentDefinitions.list(
            organizationPublicId,
            projectPublicId,
          ),
        }),
      ])
      return true
    },
    enabled:
      needsInitialization
      && operatorAccess.isSuccess
      && canInitialize,
    retry: false,
    staleTime: 0,
  })
  const missingProjectError =
    projects.isSuccess && !project
      ? new Error('The requested project is not available to this session.')
      : null
  const operatorRequiredError =
    needsInitialization && operatorAccess.isSuccess && !canInitialize
      ? new Error(
          'This project must be initialized by the local runtime.',
        )
      : null
  const projectStateError =
    projects.isSuccess && project && pdoStatus === 'invalid'
      ? new Error('The attached project folder needs attention before it can be opened.')
      : projects.isSuccess && project && !pdoStatus
        ? new Error('The project initialization state is unavailable.')
        : null
  const initializationError =
    projects.error
    || (needsInitialization ? operatorAccess.error : null)
    || initialize.error
    || missingProjectError
    || operatorRequiredError
    || projectStateError
  const activeContextKey = QUERY_KEYS.projectActiveContext(organizationPublicId, projectPublicId, sessionHash)
  const prepared = queryClient.getQueryState<UserAccount>(activeContextKey)
  const currentUserId = queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)?.user.id
  // The click has already opened this chat on the server. Publish its account
  // context after the route commits so the old chat cannot restore its context.
  const preparedAccount = isReady && chatHash && navigationType === 'PUSH' && prepared?.status === 'success'
    && prepared.data?.user.id === currentUserId
    && prepared.dataUpdatedAt === state?.pdoThreadAdmissionAt
    && Date.now() - prepared.dataUpdatedAt < threadSelectionFreshnessMs
    && isActiveProjectChat(prepared.data, { organizationPublicId, projectPublicId, sessionHash, chatHash })
    ? prepared.data : undefined
  useLayoutEffect(() => {
    if (preparedAccount && queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)?.user.id === preparedAccount.user.id) {
      queryClient.setQueryData(QUERY_KEYS.user.account, preparedAccount)
    }
  }, [preparedAccount, queryClient])

  const activeContext = useQuery({
    queryKey: activeContextKey,
    queryFn: async ({ signal }) => {
      const activeAccount = await activateProjectSession({
        organizationPublicId,
        projectPublicId,
        sessionHash,
        signal,
      })
      queryClient.setQueryData(QUERY_KEYS.user.account, activeAccount)
      return activeAccount
    },
    enabled: isReady,
    retry: false,
    staleTime: preparedAccount ? threadSelectionFreshnessMs : 0,
    refetchOnWindowFocus: false,
  })
  const activeContextNotFound =
    activeContext.error instanceof PdoApiError && activeContext.error.status === 404
  const roomRecovery = useQuery({
    queryKey: [
      'project-room-recovery',
      organizationPublicId,
      projectPublicId,
      sessionHash,
      canInitialize,
    ] as const,
    queryFn: async () => {
      if (!project) {
        throw new Error('The requested project is not available to this session.')
      }
      const openedProject = await openProjectRoom(organizationPublicId, project, {
        canInitialize,
      })
      if (openedProject.initial_room.session_hash === sessionHash) {
        throw new PdoApiError(
          'The server returned the same unavailable project room.',
          404,
        )
      }
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
        }),
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.agentDefinitions.list(
            organizationPublicId,
            openedProject.project_id,
          ),
        }),
      ])
      return openedProject
    },
    enabled: isReady && activeContextNotFound && Boolean(project),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  useEffect(() => {
    if (!needsAttachment) return
    navigate(projectsRoute, { replace: true })
  }, [navigate, needsAttachment, projectsRoute])

  useEffect(() => {
    if (!roomRecovery.data) return
    navigate(projectLibraryRoute({
      organizationPublicId,
      projectPublicId: roomRecovery.data.project_id,
    }), {
      replace: true,
      state: { pdoRecoveredProjectId: roomRecovery.data.project_id },
    })
  }, [navigate, organizationPublicId, roomRecovery.data])

  const gateError =
    initializationError || (activeContextNotFound ? roomRecovery.error : activeContext.error)
  const isOpen = isReady && activeContext.isSuccess

  const isRetrying =
    projects.isFetching
    || initialize.isFetching
    || activeContext.isFetching
    || roomRecovery.isFetching

  async function retry() {
    if (projects.isError) {
      await projects.refetch()
      return
    }
    if (needsInitialization && initialize.isError) {
      await initialize.refetch()
      return
    }
    if (activeContextNotFound) {
      await roomRecovery.refetch()
      return
    }
    if (isReady && activeContext.isError) {
      await activeContext.refetch()
      return
    }
    await projects.refetch()
  }

  if (!isOpen && !gateError) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner aria-label="Loading project" className="size-5 text-muted-foreground" />
      </div>
    )
  }

  return (
    <>
      {isOpen ? children : null}
      <AlertDialog open={Boolean(gateError)} onOpenChange={() => undefined}>
        <AlertDialogContent
          data-initialization-status={
            gateError ? 'error' : isOpen ? 'success' : 'pending'
          }
        >
          <AlertDialogHeader>
            <AlertDialogTitle>
              {activeContextNotFound
                ? 'Project room recovery failed'
                : projectStateError
                  ? 'Project unavailable'
                  : 'Project initialization failed'}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {gateError ? errorMessage(gateError) : null}
            </AlertDialogDescription>
          </AlertDialogHeader>
          {gateError ? (
            <AlertDialogFooter>
              <AlertDialogCancel
                disabled={isRetrying}
                onClick={() => navigate(projectsRoute)}
              >
                Go to Projects
              </AlertDialogCancel>
              {!operatorRequiredError && !projectStateError ? (
                <AlertDialogAction
                  disabled={isRetrying}
                  onClick={() => void retry()}
                >
                  {isRetrying ? 'Retrying...' : 'Retry'}
                </AlertDialogAction>
              ) : null}
            </AlertDialogFooter>
          ) : null}
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
}
