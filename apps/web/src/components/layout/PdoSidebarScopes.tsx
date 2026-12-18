import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
  type ReactNode,
} from 'react'
import { matchPath, useLocation, useNavigate } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Building2, Check, ChevronDown } from 'lucide-react'

import { useAuth } from '@/components/auth/AuthProvider'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { getCsrfToken, PdoApiError } from '@/lib/pdo-api'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'
import {
  ORGANIZATION_PROJECT_ROUTE_PATTERNS,
  organizationProjectsRoute,
  projectLibraryRoute,
} from '@/lib/app-routes'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import {
  ActiveOrganizationSwitchError,
  createUserOrganization,
  fetchUserAccount,
  listUserOrganizations,
  setUserActiveOrganization,
  type OrganizationMembership,
  type UserAccount,
} from '@/lib/user-api'

const RailPopupContext = createContext<string | undefined>(undefined)

export function RailPopupProvider({ popupId, children }: { popupId: string; children: ReactNode }) {
  return <RailPopupContext.Provider value={popupId}>{children}</RailPopupContext.Provider>
}

export function useRailPopupId() {
  return useContext(RailPopupContext)
}

export function useOrganizationMemberships() {
  const { account } = useAuth()
  return useQuery({
    queryKey: ['user', 'organizations', account?.user.id],
    queryFn: ({ signal }) => listUserOrganizations(signal),
    enabled: Boolean(account?.user.id),
    ...QUERY_POLICY.default,
  })
}

export function useSidebarOrganization(routeOrganizationId?: string | null) {
  const { account } = useAuth()
  const query = useOrganizationMemberships()
  const target = routeOrganizationId?.trim() || account?.organization?.public_id?.trim() || null
  const targetCanonical = target ? canonicalOrganizationPublicId(target) : null
  const organizations = query.data?.organizations ?? []
  const membership = targetCanonical
    ? organizations.find((organization) =>
      canonicalOrganizationPublicId(organization.public_id) === targetCanonical)
    : undefined
  const accountOrganization = account?.organization && targetCanonical
    && canonicalOrganizationPublicId(account.organization.public_id) === targetCanonical
    ? account.organization
    : undefined
  const resolved = membership ?? accountOrganization
  const name = resolved?.name?.trim() || null
  const state = name ? 'ready' : query.isPending ? 'loading' : query.isError ? 'error' : 'unavailable'
  return {
    organizationPublicId: resolved?.public_id ?? target,
    name,
    state: state as 'ready' | 'loading' | 'error' | 'unavailable',
    organizations,
    query,
  }
}

type PendingOrganizationSwitch = {
  id: string
  targetOrganizationPublicId: string
  sourcePath: string
  sourceLocationKey: string
  sourceOrganizationPublicId: string | null
  principalId: string
  csrfToken: string
}

type SwitchViewState = {
  phase: 'idle' | 'pending' | 'checking' | 'rejected' | 'uncertain'
  message?: string
}

type ControllerContext = {
  navigate: ReturnType<typeof useNavigate>
  queryClient: ReturnType<typeof useQueryClient>
  locationKey: string
  accountUserId: string | undefined
}

let liveIntent: PendingOrganizationSwitch | null = null
let activeSwitch: { intent: PendingOrganizationSwitch; routeKey: string; phase: 'pending' | 'checking' | 'uncertain' } | null = null
const handledSwitchIds = new Set<string>()
let latestController: ControllerContext | null = null
let viewState: SwitchViewState = { phase: 'idle' }
const listeners = new Set<() => void>()

function publishSwitchState(next: SwitchViewState) {
  viewState = next
  listeners.forEach((listener) => listener())
}

function subscribeSwitchState(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function getSwitchStateSnapshot() {
  return viewState
}

export function useOrganizationSwitchState() {
  return useSyncExternalStore(subscribeSwitchState, getSwitchStateSnapshot, getSwitchStateSnapshot)
}

function rememberHandled(id: string) {
  if (handledSwitchIds.size > 50) {
    const first = handledSwitchIds.values().next().value
    if (first) handledSwitchIds.delete(first)
  }
  handledSwitchIds.add(id)
}

function readPendingMarker(state: unknown) {
  if (!state || typeof state !== 'object') return null
  const marker = (state as Record<string, unknown>).pdoOrganizationSwitch
  if (!marker || typeof marker !== 'object') return null
  const id = (marker as Record<string, unknown>).id
  const organizationPublicId = (marker as Record<string, unknown>).organizationPublicId
  if (typeof id !== 'string' || !id.trim() || typeof organizationPublicId !== 'string' || !organizationPublicId.trim()) {
    return null
  }
  return { id, organizationPublicId: organizationPublicId.trim() }
}

function isTargetProjectsRoute(pathname: string, targetOrganizationPublicId: string) {
  if (!matchPath({ path: ORGANIZATION_PROJECT_ROUTE_PATTERNS.projects, end: true }, pathname)) return false
  const scope = currentOrganizationProjectScopeFromPath(pathname)
  return Boolean(scope && !scope.projectPublicId
    && canonicalOrganizationPublicId(scope.organizationPublicId)
      === canonicalOrganizationPublicId(targetOrganizationPublicId))
}

function isInTargetSwitchFlow(intent: PendingOrganizationSwitch, routeKey: string) {
  const controller = latestController
  if (!controller || controller.locationKey !== routeKey) return false
  if (!controller.accountUserId || controller.accountUserId !== intent.principalId) return false
  if (typeof window === 'undefined') return false
  if (getCsrfToken() !== intent.csrfToken) return false
  return isTargetProjectsRoute(window.location.pathname, intent.targetOrganizationPublicId)
}

function allowedSourcePath(intent: PendingOrganizationSwitch) {
  return intent.sourcePath.startsWith('/') && !intent.sourcePath.startsWith('//')
}

function restoreSourceIfCurrent(
  intent: PendingOrganizationSwitch,
  routeKey: string,
  account: UserAccount | null,
) {
  if (!isInTargetSwitchFlow(intent, routeKey)) return
  if (!allowedSourcePath(intent)) return
  if (account?.organization && intent.sourceOrganizationPublicId
    && canonicalOrganizationPublicId(account.organization.public_id)
      !== canonicalOrganizationPublicId(intent.sourceOrganizationPublicId)) return
  latestController?.navigate(intent.sourcePath, { replace: true })
}

function defaultRouteForOrganization(account: UserAccount, targetOrganizationPublicId: string) {
  const targetCanonical = canonicalOrganizationPublicId(targetOrganizationPublicId)
  const serverRoute = account.default_route?.trim()
  if (serverRoute && serverRoute.startsWith('/') && !serverRoute.startsWith('//')) {
    const pathname = serverRoute.split(/[?#]/)[0] ?? serverRoute
    const scope = currentOrganizationProjectScopeFromPath(pathname)
    if (scope && canonicalOrganizationPublicId(scope.organizationPublicId) === targetCanonical) {
      return serverRoute
    }
  }
  if (account.organization
    && canonicalOrganizationPublicId(account.organization.public_id) === targetCanonical
    && account.project?.project_id) {
    return projectLibraryRoute({
      organizationPublicId: targetOrganizationPublicId,
      projectPublicId: account.project.project_id,
    })
  }
  return organizationProjectsRoute({ organizationPublicId: targetOrganizationPublicId })
}

function completeSwitchedSwitch(intent: PendingOrganizationSwitch, routeKey: string, account: UserAccount) {
  const controller = latestController
  if (controller && controller.accountUserId === intent.principalId) {
    controller.queryClient.setQueryData(QUERY_KEYS.user.account, account)
    // Refresh memberships in the right organization scope so owner/role changes are reflected.
    void controller.queryClient.invalidateQueries({
      queryKey: ['user', 'organizations', intent.principalId],
    })
  }
  if (activeSwitch?.intent.id === intent.id) activeSwitch = null
  publishSwitchState({ phase: 'idle' })
  if (isInTargetSwitchFlow(intent, routeKey)) {
    const destination = defaultRouteForOrganization(account, intent.targetOrganizationPublicId)
    latestController?.navigate(destination, { replace: true, state: null })
  }
}

async function executeOrganizationSwitch(intent: PendingOrganizationSwitch, routeKey: string) {
  try {
    const account = await setUserActiveOrganization({
      organizationPublicId: intent.targetOrganizationPublicId,
      expectedUserId: intent.principalId,
      expectedCsrfToken: intent.csrfToken,
      requestId: intent.id,
      isCurrent: () => isInTargetSwitchFlow(intent, routeKey),
    })
    completeSwitchedSwitch(intent, routeKey, account)
  } catch (error) {
    if (error instanceof ActiveOrganizationSwitchError) {
      if (error.kind === 'stale') {
        if (activeSwitch?.intent.id === intent.id) activeSwitch = null
        if (viewState.phase === 'pending' || viewState.phase === 'checking') publishSwitchState({ phase: 'idle' })
        return
      }
      if (error.kind === 'uncertain') {
        if (activeSwitch?.intent.id === intent.id) activeSwitch.phase = 'uncertain'
        publishSwitchState({ phase: 'uncertain', message: error.message })
        return
      }
      const controller = latestController
      if (error.account && controller && controller.accountUserId === intent.principalId) {
        controller.queryClient.setQueryData(QUERY_KEYS.user.account, error.account)
      }
      if (activeSwitch?.intent.id === intent.id) activeSwitch = null
      publishSwitchState({ phase: 'rejected', message: error.message })
      restoreSourceIfCurrent(intent, routeKey, error.account ?? null)
      return
    }
    if (activeSwitch?.intent.id === intent.id) activeSwitch.phase = 'uncertain'
    publishSwitchState({
      phase: 'uncertain',
      message: 'We could not verify the organization switch. Retry the account check or reload PDO.',
    })
  }
}

async function retryUncertainSwitch() {
  const active = activeSwitch
  if (!active || active.phase !== 'uncertain') return
  const intent = active.intent
  const controller = latestController
  if (!controller || controller.accountUserId !== intent.principalId) {
    activeSwitch = null
    publishSwitchState({ phase: 'idle' })
    return
  }
  active.phase = 'checking'
  publishSwitchState({ phase: 'checking', message: 'Checking the account…' })
  try {
    const account = await fetchUserAccount()
    if (getCsrfToken() !== intent.csrfToken) {
      active.phase = 'uncertain'
      publishSwitchState({
        phase: 'uncertain',
        message: 'The signed-in session changed while checking the organization switch. Reload PDO to continue.',
      })
      return
    }
    if (account.user.id !== intent.principalId || latestController?.accountUserId !== intent.principalId) {
      activeSwitch = null
      publishSwitchState({ phase: 'idle' })
      return
    }
    if (account.organization
      && canonicalOrganizationPublicId(account.organization.public_id)
        === canonicalOrganizationPublicId(intent.targetOrganizationPublicId)) {
      completeSwitchedSwitch(intent, active.routeKey, account)
      return
    }
    if (latestController) {
      latestController.queryClient.setQueryData(QUERY_KEYS.user.account, account)
    }
    activeSwitch = null
    publishSwitchState({
      phase: 'rejected',
      message: 'The organization switch was not confirmed. You are still in the previous organization.',
    })
    restoreSourceIfCurrent(intent, active.routeKey, account)
  } catch {
    active.phase = 'uncertain'
    publishSwitchState({
      phase: 'uncertain',
      message: 'We still could not verify the organization switch. Retry the account check or reload PDO.',
    })
  }
}

export function PdoOrganizationSwitchController() {
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { account } = useAuth()
  const memberships = useOrganizationMemberships()

  latestController = {
    navigate,
    queryClient,
    locationKey: location.key,
    accountUserId: account?.user.id,
  }

  useEffect(() => {
    if (activeSwitch && account?.user.id && account.user.id !== activeSwitch.intent.principalId) {
      activeSwitch = null
      publishSwitchState({ phase: 'idle' })
    }
  }, [account?.user.id])

  useEffect(() => {
    const marker = readPendingMarker(location.state)
    if (!marker) {
      // Keep a freshly queued intent while the source route re-renders (for example after
      // a create refresh updates the membership cache before navigation commits). Retire it
      // only after an actual departure to another location without the switch marker.
      if (liveIntent && location.key !== liveIntent.sourceLocationKey) liveIntent = null
      return
    }
    const intent = liveIntent
    if (!intent || intent.id !== marker.id) return
    if (canonicalOrganizationPublicId(intent.targetOrganizationPublicId)
      !== canonicalOrganizationPublicId(marker.organizationPublicId)) return
    if (handledSwitchIds.has(intent.id) || activeSwitch?.intent.id === intent.id) return
    if (!isTargetProjectsRoute(location.pathname, intent.targetOrganizationPublicId)) return
    if (!account?.user.id || account.user.id !== intent.principalId) return
    if (!getCsrfToken() || getCsrfToken() !== intent.csrfToken) {
      liveIntent = null
      rememberHandled(intent.id)
      publishSwitchState({
        phase: 'rejected',
        message: 'The signed-in session changed before the switch. Sign in again.',
      })
      return
    }
    if (memberships.isError) {
      liveIntent = null
      rememberHandled(intent.id)
      publishSwitchState({
        phase: 'rejected',
        message: 'Could not verify organization access. Try again.',
      })
      restoreSourceIfCurrent(intent, location.key, null)
      return
    }
    if (!memberships.data) return
    const eligible = memberships.data.organizations.some((organization) =>
      canonicalOrganizationPublicId(organization.public_id)
        === canonicalOrganizationPublicId(intent.targetOrganizationPublicId))
    if (!eligible) {
      liveIntent = null
      rememberHandled(intent.id)
      publishSwitchState({
        phase: 'rejected',
        message: 'This organization is not available for your account.',
      })
      restoreSourceIfCurrent(intent, location.key, null)
      return
    }
    liveIntent = null
    rememberHandled(intent.id)
    const routeKey = location.key
    activeSwitch = { intent, routeKey, phase: 'pending' }
    publishSwitchState({ phase: 'pending' })
    void executeOrganizationSwitch(intent, routeKey)
  }, [
    account?.user.id,
    location.key,
    location.pathname,
    location.state,
    memberships.data,
    memberships.isError,
  ])

  return null
}

export function PdoOrganizationSwitchBanner() {
  const state = useOrganizationSwitchState()
  if (state.phase === 'idle') return null
  if (state.phase === 'pending' || state.phase === 'checking') {
    return (
      <div data-pdo-organization-switch-banner="" role="status"
        className="mx-1 mb-2 rounded-md border border-border bg-muted/50 px-2 py-1.5 text-xs text-muted-foreground">
        {state.phase === 'checking' ? 'Checking organization…' : 'Switching organization…'}
      </div>
    )
  }
  if (state.phase === 'uncertain') {
    return (
      <div data-pdo-organization-switch-banner="" role="alert"
        className="mx-1 mb-2 rounded-md border border-destructive/40 bg-destructive/5 px-2 py-1.5 text-xs text-foreground">
        <p>{state.message}</p>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <Button type="button" size="sm" variant="outline" onClick={() => void retryUncertainSwitch()}>
            Retry account check
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => window.location.reload()}>
            Reload
          </Button>
        </div>
      </div>
    )
  }
  return (
    <div data-pdo-organization-switch-banner="" role="alert"
      className="mx-1 mb-2 rounded-md border border-destructive/40 bg-destructive/5 px-2 py-1.5 text-xs text-foreground">
      <p>{state.message ?? 'The organization switch failed.'}</p>
      <div className="mt-2">
        <Button type="button" size="sm" variant="ghost" onClick={() => publishSwitchState({ phase: 'idle' })}>
          Dismiss
        </Button>
      </div>
    </div>
  )
}

function initiateOrganizationSwitch({
  organizationPublicId,
  sourceOrganizationPublicId,
  accountUserId,
  location,
  navigate,
}: {
  organizationPublicId: string
  sourceOrganizationPublicId: string | null
  accountUserId: string | undefined
  location: ReturnType<typeof useLocation>
  navigate: ReturnType<typeof useNavigate>
}): string | null {
  if (!accountUserId) return 'Sign in again to switch organizations.'
  const csrfToken = getCsrfToken()
  if (!csrfToken) return 'The session could not be verified. Reload PDO and try again.'
  const target = organizationPublicId.trim()
  if (!target) return 'Choose an organization.'
  if (viewState.phase === 'pending' || viewState.phase === 'checking' || viewState.phase === 'uncertain') {
    return 'Finish the current organization check before switching again.'
  }
  const id = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `org-switch-${Date.now()}-${Math.random().toString(36).slice(2)}`
  const sourcePath = location.pathname + location.search + location.hash
  liveIntent = {
    id,
    targetOrganizationPublicId: target,
    sourcePath: sourcePath.startsWith('/') && !sourcePath.startsWith('//') ? sourcePath : '/',
    sourceLocationKey: location.key,
    sourceOrganizationPublicId,
    principalId: accountUserId,
    csrfToken,
  }
  if (viewState.phase === 'rejected') publishSwitchState({ phase: 'idle' })
  const existingState = location.state && typeof location.state === 'object' && !Array.isArray(location.state)
    ? location.state as Record<string, unknown>
    : {}
  navigate(organizationProjectsRoute({ organizationPublicId: target }), {
    state: {
      ...existingState,
      pdoOrganizationSwitch: { id, organizationPublicId: target },
    },
  })
  return null
}

export function PdoOrganizationScopeSelector({ routeOrganizationId }: { routeOrganizationId?: string | null }) {
  const resolved = useSidebarOrganization(routeOrganizationId)
  const switchState = useOrganizationSwitchState()
  const queryClient = useQueryClient()
  const { account } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const popupId = useRailPopupId()
  const [error, setError] = useState<string | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [createName, setCreateName] = useState('')
  const [createError, setCreateError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const createAttemptRef = useRef<{ identity: string; key: string } | null>(null)
  const busy = switchState.phase === 'pending' || switchState.phase === 'checking'
    || switchState.phase === 'uncertain'
  const label = resolved.name
    ?? (resolved.state === 'loading' ? 'Loading organization…' : 'Organization unavailable')
  const capabilitySource = resolved.query.data?.create_organization_from ?? null
  const canCreate = Boolean(
    account?.user.id
    && capabilitySource
    && resolved.organizationPublicId
    && account.organization?.public_id
    && canonicalOrganizationPublicId(account.organization.public_id)
      === canonicalOrganizationPublicId(capabilitySource)
    && canonicalOrganizationPublicId(resolved.organizationPublicId)
      === canonicalOrganizationPublicId(capabilitySource),
  )

  function choose(organization: OrganizationMembership) {
    setError(null)
    if (busy) return
    if (resolved.organizationPublicId
      && canonicalOrganizationPublicId(resolved.organizationPublicId)
        === canonicalOrganizationPublicId(organization.public_id)) return
    setError(initiateOrganizationSwitch({
      organizationPublicId: organization.public_id,
      sourceOrganizationPublicId: resolved.organizationPublicId,
      accountUserId: account?.user.id,
      location,
      navigate,
    }))
  }

  async function submitCreateOrganization(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (creating) return
    setCreateError(null)
    const trimmed = createName.trim()
    if (!trimmed) {
      setCreateError('Enter an organization name.')
      return
    }
    if (trimmed.length > 240) {
      setCreateError('Organization name must be 240 characters or fewer.')
      return
    }
    if (!canCreate || !capabilitySource || !resolved.organizationPublicId || !account?.user.id) {
      setCreateError('Only the active organization owner can create an organization.')
      return
    }
    const attemptIdentity = JSON.stringify([
      account.user.id,
      canonicalOrganizationPublicId(capabilitySource),
      trimmed,
    ])
    if (!createAttemptRef.current || createAttemptRef.current.identity !== attemptIdentity) {
      const key = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `org-create-${Date.now()}-${Math.random().toString(36).slice(2)}`
      createAttemptRef.current = { identity: attemptIdentity, key }
    }
    setCreating(true)
    let created: OrganizationMembership
    try {
      const response = await createUserOrganization({
        name: trimmed,
        expectedOrganizationPublicId: capabilitySource,
        idempotencyKey: createAttemptRef.current.key,
      })
      created = response.organization
    } catch (submitError) {
      // Definitive 4xx responses can be changed and resubmitted with a fresh key.
      // Transport failures and 5xx responses may have committed: retain the key for the same attempt identity.
      if (submitError instanceof PdoApiError && submitError.status < 500) {
        createAttemptRef.current = null
      }
      setCreateError(submitError instanceof Error && submitError.message.trim()
        ? submitError.message
        : 'Could not create the organization. Try again.')
      setCreating(false)
      return
    }
    try {
      const refreshed = await listUserOrganizations()
      queryClient.setQueryData(['user', 'organizations', account.user.id], refreshed)
    } catch {
      const current = queryClient.getQueryData<{
        organizations: OrganizationMembership[]
        create_organization_from?: string | null
      }>(['user', 'organizations', account.user.id])
      if (current) {
        queryClient.setQueryData(['user', 'organizations', account.user.id], {
          ...current,
          organizations: [
            ...current.organizations.filter((item) =>
              canonicalOrganizationPublicId(item.public_id)
                !== canonicalOrganizationPublicId(created.public_id)),
            created,
          ],
        })
      }
    }
    setCreating(false)
    setCreateOpen(false)
    setCreateName('')
    setCreateError(null)
    createAttemptRef.current = null
    const switchError = initiateOrganizationSwitch({
      organizationPublicId: created.public_id,
      sourceOrganizationPublicId: capabilitySource,
      accountUserId: account.user.id,
      location,
      navigate,
    })
    if (switchError) setError(switchError)
  }

  return (
    <div data-sidebar-scope-controls="" className="min-w-0">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button type="button" aria-label={`Switch organization, ${label}`} title={label}
            data-testid="organization-scope-selector"
            className="pdo-rail-row flex min-h-9 w-full shrink-0 items-center gap-2 rounded-md px-2 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
            <Building2 aria-hidden="true" className="size-4 shrink-0" />
            <span className="min-w-0 flex-1 truncate text-left font-medium text-foreground">{label}</span>
            <ChevronDown aria-hidden="true" className="size-3 shrink-0" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="right" align="start" sideOffset={8} data-pdo-rail-popup={popupId}
          className="max-h-[70dvh] w-64 overflow-y-auto">
          {resolved.query.isPending && !resolved.organizations.length
            ? <DropdownMenuItem disabled>Loading organizations…</DropdownMenuItem> : null}
          {!resolved.query.isPending && !resolved.query.isError && !resolved.organizations.length
            ? <DropdownMenuItem disabled>No organizations</DropdownMenuItem> : null}
          {resolved.organizations.map((organization) => {
            const current = resolved.organizationPublicId
              && canonicalOrganizationPublicId(resolved.organizationPublicId)
                === canonicalOrganizationPublicId(organization.public_id)
            return (
              <DropdownMenuItem key={organization.public_id} disabled={busy}
                aria-current={current ? 'true' : undefined} onSelect={() => choose(organization)}>
                <span className="min-w-0 flex-1 truncate">{organization.name}</span>
                {current && <Check aria-label="Current organization" className="ml-auto size-4 shrink-0" />}
              </DropdownMenuItem>
            )
          })}
          {canCreate ? <>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={busy} onSelect={() => {
              setError(null)
              setCreateError(null)
              setCreateOpen(true)
            }}>Create organization</DropdownMenuItem>
          </> : null}
          {resolved.query.isError ? <>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled>Could not load organizations</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void resolved.query.refetch()}>Retry organization list</DropdownMenuItem>
          </> : null}
        </DropdownMenuContent>
      </DropdownMenu>
      {error ? <p role="alert" className="px-2 pt-1 text-xs text-destructive">{error}</p> : null}
      <Dialog open={createOpen} onOpenChange={(open) => {
        if (!open && creating) return
        setCreateOpen(open)
        if (!open) setCreateError(null)
      }}>
        <DialogContent data-pdo-rail-popup={popupId} data-testid="create-organization-dialog">
          <DialogHeader>
            <DialogTitle>Create organization</DialogTitle>
            <DialogDescription>Create a new organization owned by your current account.</DialogDescription>
          </DialogHeader>
          <form onSubmit={(event) => void submitCreateOrganization(event)}>
            <div className="grid gap-2">
              <Label htmlFor="pdo-create-organization-name">Organization name</Label>
              <Input id="pdo-create-organization-name" maxLength={240} value={createName}
                disabled={creating} autoComplete="organization"
                onChange={(event) => {
                  setCreateName(event.target.value)
                  if (createError) setCreateError(null)
                }} />
            </div>
            {createError ? <p role="alert" className="pt-2 text-sm text-destructive">{createError}</p> : null}
            <DialogFooter className="pt-4">
              <Button type="button" variant="outline" disabled={creating} onClick={() => {
                setCreateOpen(false)
                setCreateError(null)
              }}>Cancel</Button>
              <Button type="submit" disabled={creating || !createName.trim()}>
                {creating ? 'Creating…' : 'Create'}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}

export function PdoOrganizationStaticName({ routeOrganizationId }: { routeOrganizationId?: string | null }) {
  const resolved = useSidebarOrganization(routeOrganizationId)
  const label = resolved.name
    ?? (resolved.state === 'loading' ? 'Loading organization…' : 'Organization unavailable')
  return (
    <div data-sidebar-scope-controls="" className="min-w-0 px-2 py-1">
      <span data-sidebar-scope-static-organization=""
        className="block min-w-0 truncate text-left text-[13px] font-semibold leading-5 text-foreground">
        {label}
      </span>
    </div>
  )
}
