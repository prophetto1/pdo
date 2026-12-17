import { Plus, X } from 'lucide-react'
import { createContext, useContext, useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'
import { createPath, Link, matchPath, Outlet, parsePath, useLocation, useNavigate, useNavigation, useNavigationType } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { navigationRailItems } from '@/components/layout/PdoNavigationRail'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { ORGANIZATION_PROJECT_ROUTE_PATTERNS as PROJECT, projectPageRoutes } from '@/lib/app-routes'
import { PROJECT_THREADS_PARAM, projectNavigationDestinations } from '@/lib/project-context-navigation'
import { pdoTaskerOrigin } from '@/lib/tasker-client'

type Page = keyof typeof projectPageRoutes
type Tab = { page: Page; href: string }
type Scope = Parameters<typeof projectPageRoutes.library>[0]
type TabChange = { from: string; href: string; close?: Page; focus?: boolean }
type OpenTabs = {
  scope: string
  locationKey: string
  active: Page
  pages: Tab[]
  focusActive: boolean
}
type VisibleTabs = OpenTabs & {
  project: Scope
  pending: boolean
  editorBlocked: boolean
  canNavigate: () => boolean
  closeInactive: (page: Page) => void
}

const MAX_WORKSPACE_TABS = 5
const WorkspaceTabsContext = createContext<VisibleTabs | null>(null)
const destinations = projectNavigationDestinations(Boolean(pdoTaskerOrigin))
const matches = (pattern: string, pathname: string) => matchPath({ path: pattern, end: false }, pathname)

function projectTab(pathname: string) {
  const params = matches(PROJECT.projectRoot, pathname)?.params
  if (!params?.organizationPublicId || !params.projectPublicId) return null
  const project = { organizationPublicId: params.organizationPublicId, projectPublicId: params.projectPublicId }
  const page: Page | undefined = matches(PROJECT.projectSettings, pathname) ? 'settings' : destinations.find((item) => item === 'threads'
    ? matches(PROJECT.recent, pathname) || matches(PROJECT.session, pathname)
    : matches(PROJECT[item], pathname))
  return page ? { project, page } : null
}

function observePage(previous: OpenTabs | null, scope: string, key: string, tab: Tab, change?: TabChange): OpenTabs {
  if (previous?.scope !== scope) {
    return { scope, locationKey: key, active: tab.page, pages: [tab], focusActive: false }
  }
  if (previous.locationKey === key) return previous

  // Only a committed navigation from the exact previous location can append or close a tab.
  const intent = change?.from === previous.locationKey && change.href === tab.href ? change : undefined
  const closingPage = intent?.close
  const remaining = closingPage === previous.active
    ? previous.pages.filter((page) => page.page !== closingPage)
    : previous.pages
  const existingIndex = remaining.findIndex((page) => page.page === tab.page)
  const previousIndex = remaining.findIndex((page) => page.page === previous.active)
  const shouldReplace = previousIndex >= 0 && (!intent || remaining.length >= MAX_WORKSPACE_TABS)
  const replacementIndex = shouldReplace ? previousIndex : remaining.length
  const pages = [...remaining]
  pages[existingIndex >= 0 ? existingIndex : replacementIndex] = tab
  return { scope, locationKey: key, active: tab.page, pages, focusActive: intent?.focus === true }
}

export function PdoWorkspaceTabsOutlet() {
  const { account } = useAuth()
  return (
    <PdoWorkspaceTabsProvider key={account?.user.id}>
      <Outlet />
    </PdoWorkspaceTabsProvider>
  )
}

/** Keep project tabs above the outlet so switching between page shells preserves them. */
function PdoWorkspaceTabsProvider({ children }: { children: ReactNode }) {
  const location = useLocation()
  const navigationType = useNavigationType()
  const pending = useNavigation().state !== 'idle'
  const [stored, setStored] = useState<OpenTabs | null>(null)
  const [blockedLocationKey, setBlockedLocationKey] = useState<string | null>(null)
  const route = projectTab(location.pathname)
  const current = route ? observePage(
    stored,
    JSON.stringify([route.project.organizationPublicId, route.project.projectPublicId]),
    location.key,
    { page: route.page, href: location.pathname + location.search + location.hash },
    navigationType === 'POP' ? undefined : location.state?.pdoWorkspaceTabChange,
  ) : stored

  useLayoutEffect(() => {
    if (current !== stored) setStored(current)
  }, [current, stored])

  function canNavigate() {
    if (pending) return false
    // The address can change while React is still rendering the previous project.
    const address = matches(PROJECT.projectRoot, window.location.pathname)?.params
    if (route && (address?.organizationPublicId !== route.project.organizationPublicId
      || address?.projectPublicId !== route.project.projectPublicId)) return false
    const uploading = matchPath(PROJECT.projectFiles, location.pathname)
      && new URLSearchParams(location.search).get('action') === 'upload'
    if (matchPath(PROJECT.agentsNew, location.pathname) || uploading) {
      setBlockedLocationKey(location.key)
      return false
    }
    return true
  }

  function closeInactive(page: Page) {
    setStored((tabs) => tabs?.locationKey === location.key && tabs.active !== page
      ? { ...tabs, pages: tabs.pages.filter((item) => item.page !== page) }
      : tabs)
  }

  const visible = route && current ? {
    ...current, project: route.project, pending, editorBlocked: blockedLocationKey === location.key,
    canNavigate, closeInactive,
  } : null
  return (
    <WorkspaceTabsContext.Provider value={visible}>
      {children}
    </WorkspaceTabsContext.Provider>
  )
}

export function usePdoWorkspaceTabs() {
  return useContext(WorkspaceTabsContext)
}

function isInAppClick(event: MouseEvent<HTMLAnchorElement>) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey
}

function tabDestination(tabs: OpenTabs, to: string, focus = false) {
  const change: TabChange = { from: tabs.locationKey, href: to, focus }
  return { to, state: { pdoWorkspaceTabChange: change } }
}

function threadsSidebarDestination(savedHref: string, fallback: string) {
  const { pathname, search, hash } = parsePath(savedHref)
  if (!pathname || !matches(PROJECT.session, pathname)) return fallback
  const query = new URLSearchParams(search)
  query.set(PROJECT_THREADS_PARAM, '1')
  return createPath({ pathname, search: query.toString(), hash })
}

export function workspaceSidebarTabLink(tabs: VisibleTabs | null, page: Page, href: string) {
  if (!tabs) return { to: href }
  const savedHref = tabs.pages.find((tab) => tab.page === page)?.href
  const to = page === 'threads' && savedHref ? threadsSidebarDestination(savedHref, href) : savedHref ?? href
  return {
    ...tabDestination(tabs, to),
    onClick: (event: MouseEvent<HTMLAnchorElement>) => {
      if (isInAppClick(event) && !tabs.canNavigate()) event.preventDefault()
    },
  }
}

export function PdoWorkspaceRouteTabs({ tabs, projectName, ownsPageTitle }: {
  tabs: VisibleTabs
  projectName: string
  ownsPageTitle: boolean
}) {
  const navigate = useNavigate()
  const { canNavigate, pending } = tabs
  const list = useRef<HTMLDivElement>(null)
  const focusedCommit = useRef<string | null>(null)

  useLayoutEffect(() => {
    const scroller = list.current
    const active = scroller?.querySelector('[data-active]')
    if (!scroller || !active) return
    const revealActive = () => active.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    revealActive()
    if (tabs.focusActive && focusedCommit.current !== tabs.locationKey) {
      focusedCommit.current = tabs.locationKey
      active.querySelector<HTMLAnchorElement>('[aria-current="page"]')?.focus({ preventScroll: true })
    }
    const resize = new ResizeObserver(revealActive)
    resize.observe(scroller)
    return () => resize.disconnect()
  }, [tabs.locationKey, tabs.focusActive])

  function openPage(page: Page) {
    if (page === tabs.active || !canNavigate()) return
    const existing = tabs.pages.find((tab) => tab.page === page)
    const { to, state } = tabDestination(tabs, existing?.href ?? projectPageRoutes[page](tabs.project), true)
    void navigate(to, { state })
  }

  function closePage(tab: Tab, index: number) {
    if (tabs.pages.length < 2 || pending) return
    if (tab.page !== tabs.active) {
      tabs.closeInactive(tab.page)
      list.current?.querySelector<HTMLAnchorElement>('[aria-current="page"]')?.focus()
      return
    }
    if (!canNavigate()) return
    const neighbor = tabs.pages[index - 1] ?? tabs.pages[index + 1]
    const change: TabChange = { from: tabs.locationKey, href: neighbor.href, close: tab.page, focus: true }
    void navigate(neighbor.href, { replace: true, state: { pdoWorkspaceTabChange: change } })
  }

  function handleKeys(event: KeyboardEvent<HTMLAnchorElement>, index: number) {
    const links = list.current?.querySelectorAll<HTMLAnchorElement>('[data-pdo-workspace-tab-link]')
    if (!links?.length) return
    const destinations = {
      ArrowLeft: (index + links.length - 1) % links.length,
      ArrowRight: (index + 1) % links.length,
      Home: 0,
      End: links.length - 1,
    }
    if (event.key === 'Delete' && tabs.pages.length > 1) {
      event.preventDefault()
      closePage(tabs.pages[index], index)
    } else if (Object.hasOwn(destinations, event.key)) {
      event.preventDefault()
      links[destinations[event.key as keyof typeof destinations]]?.focus()
    }
  }

  return (
    <nav className="pdo-workspace-tab-strip" data-pdo-workspace-tab-strip aria-label="Open workspace pages">
      <div className="pdo-workspace-tab-list" ref={list}>
        {tabs.pages.map((tab, index) => {
          const { icon: Icon, label } = navigationRailItems[tab.page]
          const active = tab.page === tabs.active
          return (
            <div key={tab.page} className="pdo-workspace-tab" data-active={active ? '' : undefined}>
              <Link to={tab.href} className="pdo-workspace-tab-link" data-pdo-workspace-tab-link
                aria-current={active ? 'page' : undefined} aria-label={`${label} tab`} title={label}
                onKeyDown={(event) => handleKeys(event, index)}
                onClick={(event) => {
                  if (isInAppClick(event) && (active || !canNavigate())) event.preventDefault()
                }}>
                <Icon aria-hidden="true" />
                {active && ownsPageTitle
                  ? <h1><span className="sr-only">{projectName} / </span>{label}</h1>
                  : <span>{label}</span>}
              </Link>
              {tabs.pages.length > 1 && (
                <Button type="button" size="icon" variant="ghost" className="pdo-workspace-tab-close"
                  aria-label={`Close ${label} tab`} disabled={pending} onClick={() => closePage(tab, index)}>
                  <X aria-hidden="true" />
                </Button>
              )}
            </div>
          )
        })}
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" size="icon" variant="ghost" className="pdo-workspace-tab-add"
            aria-label="Open page in new tab" disabled={pending}>
            <Plus aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" aria-label="Open in new tab">
          {destinations.map((page) => {
            const { icon: Icon, label } = navigationRailItems[page]
            return <DropdownMenuItem key={page} onSelect={() => openPage(page)}>
              <Icon aria-hidden="true" />{label}
            </DropdownMenuItem>
          })}
        </DropdownMenuContent>
      </DropdownMenu>
      <span className="pdo-workspace-tab-notice" role="status">{tabs.editorBlocked && 'Finish or close the editor before switching tabs.'}</span>
    </nav>
  )
}
