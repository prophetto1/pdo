import { BookOpen, Building2, ChevronDown, CircleDot, Clock, Files, Folder, FolderOpen, House, ListChecks, NotebookText, MessagesSquare, Settings, Users } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Link, matchPath, useLocation, type LinkProps } from 'react-router'

import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { useAuth } from '@/components/auth/AuthProvider'
import { ADMIN_AI_ROUTES, aiSettingsHref, aiSettingsOrigin, currentAdminAiSection, readAiSettingsOrigin, threadAiSettingsHref } from '@/lib/admin-ai-routes'
import { APP_ROUTES, ORGANIZATION_PROJECT_ROUTE_PATTERNS, organizationAgentsRoute, organizationHomeRoute, organizationProjectsRoute, organizationSettingsRoute } from '@/lib/app-routes'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'
import { cn } from '@/lib/cn'
import { useShellUiStore } from '@/stores/shell-ui-store'
import {
  PdoOrganizationSwitchBanner,
  PdoOrganizationSwitchController,
  RailPopupProvider,
  useRailPopupId,
} from './PdoSidebarScopes'
import { SidebarScopeTabs, type SidebarScope } from './SidebarScopeTabs'
import { SignedInRailAccountFooter } from '@/components/workbench/RailAccountFooter'

export const navigationRailItems = {
  projects: { label: 'Projects', icon: Folder },
  threads: { label: 'Threads', icon: MessagesSquare },
  routines: { label: 'Routines', icon: Clock },
  issues: { label: 'Issues', icon: CircleDot },
  tasks: { label: 'Tasks', icon: ListChecks },
  knowledge: { label: 'Knowledge', icon: NotebookText },
  agents: { label: 'Agents', icon: Users },
  library: { label: 'File Explorer', icon: Files },
  projectFiles: { label: 'Project Files', icon: FolderOpen },
  skills: { label: 'Skills', icon: BookOpen },
  settings: { label: 'Project settings', icon: Settings },
}

export function railRowClass(expanded: boolean, active = false) {
  return cn('pdo-rail-row flex min-h-9 w-full shrink-0 items-center gap-2 rounded-md px-2 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring',
    active && 'font-medium', !expanded && 'justify-center')
}

export function PdoRailLink({ item, to, state, onClick, active = false, expanded }: {
  item: keyof typeof navigationRailItems
  to: string
  state?: unknown
  onClick?: LinkProps['onClick']
  active?: boolean
  expanded: boolean
}) {
  const { label, icon: Icon } = navigationRailItems[item]
  const link = (
    <Link to={to} state={state} onClick={onClick} aria-label={label} title={label} aria-current={active ? 'page' : undefined}
      className={railRowClass(expanded, active)}>
      <Icon aria-hidden="true" className="size-4 shrink-0" />
      {expanded && <span className="truncate">{label}</span>}
    </Link>
  )
  if (expanded) return link
  return <Tooltip><TooltipTrigger asChild>{link}</TooltipTrigger><TooltipContent side="right">{label}</TooltipContent></Tooltip>
}

/**
 * Compact-rail trigger for PDO's workspace menu. Its accessible name, destination
 * labels and routes are unchanged; the expanded Organization tab renders the
 * organization destinations as inline rows through PdoOrganizationNavRows.
 */
export function PdoOrganizationMenu({ expanded, homeHref }: { expanded: boolean; homeHref: string }) {
  const location = useLocation()
  const { account } = useAuth()
  const popupId = useRailPopupId() ?? 'pdo-primary-navigation-popup'
  const workspace = account?.organization?.name || 'Workspace'
  const organizationPublicId = currentOrganizationProjectScopeFromPath(location.pathname)?.organizationPublicId
    ?? account?.organization?.public_id
  const origin = aiSettingsOrigin(location.pathname, location.search)
  const settingsOrigin = currentAdminAiSection(location.pathname) ? readAiSettingsOrigin(location.search) : origin
  const setupHref = (section: string) => origin?.kind === 'chat'
    ? threadAiSettingsHref(location.pathname, location.search, section)
    : aiSettingsHref(section, settingsOrigin)
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" title={expanded ? 'Organization menu' : workspace}
          aria-label={`Workspace menu, ${workspace}`} className={railRowClass(expanded)}>
          <Building2 aria-hidden="true" className="size-4 shrink-0" />
          {expanded && <>
            <span className="min-w-0 flex-1 truncate text-left">Organization menu</span>
            <ChevronDown className="size-3" aria-hidden="true" />
          </>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="right" align="start" sideOffset={8} data-pdo-rail-popup={popupId}>
        <DropdownMenuItem asChild><Link to={homeHref}>Workspace overview</Link></DropdownMenuItem>
        {organizationPublicId ? <DropdownMenuItem asChild>
          <Link to={organizationSettingsRoute({ organizationPublicId })}>Organization settings</Link>
        </DropdownMenuItem> : null}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild><Link to={setupHref(ADMIN_AI_ROUTES.overview)}>AI configuration</Link></DropdownMenuItem>
        <DropdownMenuItem asChild><Link to={setupHref(ADMIN_AI_ROUTES.catalog)}>Models &amp; connections</Link></DropdownMenuItem>
        <DropdownMenuItem asChild><Link to={setupHref(ADMIN_AI_ROUTES.harnesses)}>Runtimes</Link></DropdownMenuItem>
        <DropdownMenuItem asChild><Link to={APP_ROUTES.localEnvironment}>Local environment</Link></DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export const organizationRailItems = [
  { id: 'home', label: 'Home', icon: House },
  { id: 'projects', label: 'Projects', icon: Folder },
  { id: 'ai', label: 'AI', icon: Users },
  { id: 'settings', label: 'Settings', icon: Settings },
] as const

/** Expanded Organization-tab destinations. Mirrors Lia's rail rows without the Integrations link PDO does not own yet. */
export function PdoOrganizationNavRows({ organizationPublicId }: { organizationPublicId?: string | null }) {
  const { pathname } = useLocation()
  if (!organizationPublicId) return null
  const scope = { organizationPublicId }
  const onPath = (pattern: string) => Boolean(matchPath({ path: pattern, end: false }, pathname))
  const onProjectRoute = Boolean(currentOrganizationProjectScopeFromPath(pathname)?.projectPublicId)
  const hrefs = {
    home: organizationHomeRoute(scope),
    projects: organizationProjectsRoute(scope),
    ai: organizationAgentsRoute(scope),
    settings: organizationSettingsRoute(scope),
  } as const
  const active = {
    home: onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.home),
    projects: onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.projects) || onProjectRoute,
    ai: onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.organizationAgents),
    settings: onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.settings),
  } as const
  return (
    <>
      {organizationRailItems.map(({ id, label, icon: Icon }) => (
        <Link key={id} to={hrefs[id]} aria-label={label} title={label}
          aria-current={active[id] ? 'page' : undefined} className={railRowClass(true, active[id])}>
          <Icon aria-hidden="true" className="size-4 shrink-0" />
          <span className="truncate">{label}</span>
        </Link>
      ))}
    </>
  )
}

const narrowNavigation = '(max-width: 1023px)'

export function PdoNavigationRail({ context, homeHref, children }: {
  context: 'organization' | 'project'
  homeHref: string
  children: (expanded: boolean, scope: SidebarScope) => ReactNode
}) {
  const preferredExpanded = useShellUiStore((state) => state.railExpanded)
  const initializeRail = useShellUiStore((state) => state.initializeRail)
  const setExpanded = useShellUiStore((state) => state.setRailExpanded)
  const [narrow, setNarrow] = useState(() => window.matchMedia(narrowNavigation).matches)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [scope, setScope] = useState<SidebarScope>(context === 'project' ? 'project' : 'organization')
  const toggle = useRef<HTMLButtonElement>(null)
  const sidebar = useRef<HTMLElement>(null)
  const location = useLocation()
  const popupId = `pdo-rail-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
  const defaultScope: SidebarScope = context === 'project' ? 'project' : 'organization'
  const pathProjectId = currentOrganizationProjectScopeFromPath(location.pathname)?.projectPublicId ?? null
  const expanded = narrow ? mobileOpen : preferredExpanded

  useEffect(() => { initializeRail(true) }, [initializeRail])
  useEffect(() => {
    const query = window.matchMedia(narrowNavigation)
    const resize = () => { setNarrow(query.matches); setMobileOpen(false) }
    query.addEventListener('change', resize)
    // A route can mount while the viewport crosses the breakpoint.
    setNarrow(query.matches)
    return () => query.removeEventListener('change', resize)
  }, [])
  useEffect(() => { setMobileOpen(false) }, [location.key])
  useEffect(() => { setScope(defaultScope) }, [defaultScope, pathProjectId])
  useEffect(() => {
    if (narrow && !mobileOpen) setScope(defaultScope)
  }, [defaultScope, narrow, mobileOpen])
  useEffect(() => {
    if (mobileOpen) sidebar.current?.querySelector<HTMLElement>('button, a')?.focus()
  }, [mobileOpen])

  const closeMobile = () => {
    setMobileOpen(false)
    setScope(defaultScope)
    toggle.current?.focus()
  }
  const organization = context === 'organization'
  const toggleLabel = expanded ? 'Collapse navigation' : 'Expand navigation'
  return (
    <TooltipProvider delayDuration={140}>
      <RailPopupProvider popupId={popupId}>
        <div data-pdo-navigation-frame="" data-overlay={narrow ? '' : undefined} className="relative h-full shrink-0">
          {narrow && mobileOpen && <button type="button" tabIndex={-1} aria-label="Close navigation"
            onClick={closeMobile} className="fixed inset-0 z-30 bg-black/20" />}
          <aside id="pdo-primary-navigation" ref={sidebar} aria-label={organization ? 'PDO global navigation' : 'Project sidebar'}
            data-global-compact-rail={organization ? '' : undefined}
            data-context-sidebar={organization ? undefined : ''} data-testid={organization ? 'organization-sidebar' : 'context-sidebar'}
            data-expanded={expanded}
            onKeyDown={(event) => { if (event.key === 'Escape' && mobileOpen) { event.stopPropagation(); closeMobile() } }}
            onBlur={(event) => {
              if (!mobileOpen) return
              const next = event.relatedTarget
              if (next instanceof Element) {
                if (event.currentTarget.contains(next)) return
                if (next.closest(`[data-pdo-rail-popup="${popupId}"]`)) return
              }
              setMobileOpen(false)
            }}
            className={cn('pdo-navigation-rail relative flex h-full shrink-0 flex-col',
              narrow && mobileOpen && 'absolute inset-y-0 left-0 z-40 shadow-lg')}>
            <div data-sidebar-brand-row className={cn('mb-3 flex h-8 shrink-0 items-center gap-1', expanded ? 'justify-between' : 'justify-center')}>
              {expanded && <span className="px-2 text-sm font-semibold tracking-tight">PDO</span>}
              <button type="button" ref={toggle} aria-label={toggleLabel} title={toggleLabel}
                aria-expanded={expanded} aria-controls="pdo-primary-navigation" data-primary-sidebar-toggle
                onClick={() => narrow ? setMobileOpen(!mobileOpen) : setExpanded(!expanded)}
                className="pdo-sidebar-toggle grid size-8 shrink-0 place-items-center rounded-md hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
                {!expanded && <span className="text-sm font-semibold tracking-tight" aria-hidden="true" data-sidebar-brand-mark>PDO</span>}
                <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
                  stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
                  data-sidebar-layout-icon>
                  <rect x="4" y="4" width="16" height="16" rx="2" />
                  <path d="M9 7.5v9" />
                </svg>
              </button>
            </div>
            <PdoOrganizationSwitchController />
            {expanded && (
              <div data-sidebar-scope-tabs-row="" className="mb-2 px-0.5">
                <SidebarScopeTabs value={scope} onValueChange={setScope} />
              </div>
            )}
            <PdoOrganizationSwitchBanner />
            {!expanded && <PdoOrganizationMenu expanded={false} homeHref={homeHref} />}
            {children(expanded, scope)}
            <div data-pdo-sidebar-account="" className="shrink-0">
              <SignedInRailAccountFooter expanded={expanded} placement="sidebar" />
            </div>
          </aside>
        </div>
      </RailPopupProvider>
    </TooltipProvider>
  )
}
