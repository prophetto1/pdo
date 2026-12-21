import { BookOpen, CircleDot, Clock, Files, Folder, FolderOpen, House, ListChecks, NotebookText, MessagesSquare, Settings, Users } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Link, matchPath, useLocation, type LinkProps } from 'react-router'

import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { aiSettingsOrigin, showsThreadHarnessSetup, threadAiSettingsHref } from '@/lib/harness-setup'
import { ORGANIZATION_PROJECT_ROUTE_PATTERNS, organizationSettingsHarnessesRoute, organizationHomeRoute, organizationProjectsRoute, organizationSettingsRoute } from '@/lib/app-routes'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'
import { cn } from '@/lib/cn'
import { useShellUiStore } from '@/stores/shell-ui-store'
import {
  PdoOrganizationSwitchBanner,
  PdoOrganizationSwitchController,
  RailPopupProvider,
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
    <Link to={to} state={state} onClick={onClick} aria-label={label} title={expanded ? label : undefined} aria-current={active ? 'page' : undefined}
      className={railRowClass(expanded, active)}>
      <Icon aria-hidden="true" className="size-4 shrink-0" />
      {expanded && <span className="truncate">{label}</span>}
    </Link>
  )
  if (expanded) return link
  return <Tooltip><TooltipTrigger asChild>{link}</TooltipTrigger><TooltipContent role="tooltip" side="right" sideOffset={6}>{label}</TooltipContent></Tooltip>
}

export const organizationRailItems = [
  { id: 'home', label: 'Home', icon: House },
  { id: 'projects', label: 'Projects', icon: Folder },
  { id: 'ai', label: 'AI', icon: Users },
  { id: 'settings', label: 'Settings', icon: Settings },
] as const

export function PdoOrganizationNavRows({ organizationPublicId, expanded }: {
  organizationPublicId?: string | null
  expanded: boolean
}) {
  const { pathname, search } = useLocation()
  if (!organizationPublicId) return null
  const scope = { organizationPublicId }
  const onPath = (pattern: string) => Boolean(matchPath({ path: pattern, end: false }, pathname))
  const onProjectRoute = Boolean(currentOrganizationProjectScopeFromPath(pathname)?.projectPublicId)
  const inThread = aiSettingsOrigin(pathname, search)?.kind === 'chat'
  const inSetup = onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.settingsHarnesses)
    || (inThread && showsThreadHarnessSetup(new URLSearchParams(search)))
  const hrefs = {
    home: organizationHomeRoute(scope),
    projects: organizationProjectsRoute(scope),
    ai: inThread ? threadAiSettingsHref(pathname, search) : organizationSettingsHarnessesRoute(scope),
    settings: organizationSettingsRoute(scope),
  } as const
  const active = {
    home: onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.home),
    projects: !inSetup && (onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.projects) || onProjectRoute),
    ai: inSetup,
    settings: !inSetup && onPath(ORGANIZATION_PROJECT_ROUTE_PATTERNS.settings),
  } as const
  return organizationRailItems.map(({ id, label, icon: Icon }) => {
    const link = (
      <Link key={id} to={hrefs[id]} aria-label={label} title={expanded ? label : undefined}
        aria-current={active[id] ? 'page' : undefined} className={railRowClass(expanded, active[id])}>
        <Icon aria-hidden="true" className="size-4 shrink-0" />
        {expanded && <span className="truncate">{label}</span>}
      </Link>
    )
    return expanded ? link : (
      <Tooltip key={id}><TooltipTrigger asChild>{link}</TooltipTrigger><TooltipContent role="tooltip" side="right" sideOffset={6}>{label}</TooltipContent></Tooltip>
    )
  })
}

const narrowNavigation = '(max-width: 1023px)'

export function PdoNavigationRail({ context, children }: {
  context: 'organization' | 'project'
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
            <div data-sidebar-scope-tabs-row="" className="mb-2 shrink-0 px-0.5">
              <SidebarScopeTabs compact={!expanded} value={scope} onValueChange={setScope} />
            </div>
            <PdoOrganizationSwitchBanner />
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
