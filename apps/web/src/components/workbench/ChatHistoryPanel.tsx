import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { IconFolder, IconLayoutSidebarLeftCollapse, IconMessageCircle, IconPlus, IconSearch, IconX } from '@tabler/icons-react'
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { useCreateChatSession } from '@/hooks/use-create-chat-session'
import { projectNeedsFolderSelection, projectOpenAction } from '@/hooks/use-open-project'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { organizationProjectsRoute, projectChatRoute, projectRecentRoute, projectSessionChatRoute } from '@/lib/app-routes'
import { listRecentConversations, patchConversation } from '@/lib/home-start-api'
import { errorMessage, PdoApiError } from '@/lib/pdo-api'
import { withThreadReturn } from '@/lib/project-context-navigation'
import { activateProjectSession, isActiveProjectChat } from '@/lib/project-session-access'
import { listProjects } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalSessionHash } from '@/lib/route-segments'
import { firstOpenProjectSessionChat, listProjectSessionChats, projectSessionChatsQueryKey } from '@/lib/session-chats-api'
import { type UserAccount } from '@/lib/user-api'
import './project-threads.css'
import './group-threads-nav.css'

// Row layout and selected/focus treatments adapted from OpenAgents ThreadRow.
// See apps/web/third-party/openagents for provenance and the Apache-2.0 license.
type Props = {
  organizationPublicId: string
  projectPublicId: string
  projectName?: string
  sessionHash?: string
  currentTitle?: string | null
  currentPreview?: string
  focusOnOpen?: boolean
  onClose?: () => void
  onSelect?: (current: boolean) => void
  archived?: boolean
  fileView?: 'working-folder' | 'images' | null
  returnThread?: string | null
  team?: ReactNode
}

const updatedFormat = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' })
const pageSize = 40
const folderPrerequisites = {
  ready: '',
  unattached: 'Attach a working folder to open or start a thread.',
  unavailable: 'The project folder is unavailable. Locate it to open or start a thread.',
  uninitialized: 'Initialize the working folder to start a new thread.',
  invalid: 'Repair the working folder to open or start a thread.',
}

export function ChatHistoryPanel({
  organizationPublicId, projectPublicId, projectName, sessionHash = '', currentTitle, currentPreview,
  focusOnOpen, onClose, onSelect, archived = false, fileView, returnThread = null, team,
}: Props) {
  const [search, setSearch] = useState('')
  const [selection, setSelection] = useState<{ locationKey: string; pending?: string; error?: string }>()
  const openingThread = useRef<AbortController | null>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const scrollPane = useRef<HTMLDivElement>(null)
  const { key: locationKey } = useLocation()
  const { account } = useAuth()
  const userId = account?.user.id
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const scope = { organizationPublicId, projectPublicId }
  const createChat = useCreateChatSession()
  const projects = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
    queryFn: () => listProjects(organizationPublicId),
    ...QUERY_POLICY.default,
  })
  const project = projects.data?.items.find(item => item.project_id === projectPublicId)
  const status = project?.pdo?.status
  const operator = usePlatformOperatorAccess()
  const folderAction = project && (status === 'unattached' || status === 'unavailable') && operator.data?.allowed
    ? projectOpenAction(project) : null
  const canOpen = project && !projects.isError && !projectNeedsFolderSelection(project)
  const canCreate = !archived && !projects.isError && status === 'ready'
  const projectLabel = project?.name || projectName
  const listRoute = projectRecentRoute(scope)
  const alternateView = withThreadReturn(archived ? listRoute : `${listRoute}?view=archived`, returnThread)
  const fileSearch = fileView ? `?${new URLSearchParams({ fileView })}` : ''
  const threadQueryKey = ['project-threads', organizationPublicId, projectPublicId] as const
  const recent = useInfiniteQuery({
    queryKey: [...threadQueryKey, archived],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => listRecentConversations(pageSize, { archived, pageId: pageParam }, scope),
    getNextPageParam: (page, _pages, _current, seen) => page.next_page_id && !seen.includes(page.next_page_id) ? page.next_page_id : undefined,
    enabled: Boolean(organizationPublicId && projectPublicId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  })
  const restore = useMutation({
    mutationFn: (restoredHash: string) => patchConversation(restoredHash, { archived: false }, scope),
    onSuccess: (_result, restoredHash) => {
      void queryClient.invalidateQueries({ queryKey: threadQueryKey })
      void queryClient.invalidateQueries({ queryKey: ['home-start', 'recent-conversations', organizationPublicId, projectPublicId] })
      navigate(canOpen ? projectChatRoute({ ...scope, sessionHash: restoredHash }) : listRoute)
    },
  })
  useEffect(() => {
    if (focusOnOpen) searchInput.current?.focus()
  }, [focusOnOpen])
  const query = search.trim().toLocaleLowerCase()
  const { hasNextPage, isFetching, isError, fetchNextPage } = recent
  useEffect(() => {
    if (query && hasNextPage && !isFetching && !isError) void fetchNextPage()
  }, [fetchNextPage, hasNextPage, isFetching, isError, query])
  const active = canonicalSessionHash(sessionHash)
  const conversations = (recent.data?.pages.flatMap(page => page.items) ?? [])
    .filter(row => (row.title || 'Untitled chat').toLocaleLowerCase().includes(query))
  const currentSelection = selection?.locationKey === locationKey ? selection : undefined

  useLayoutEffect(() => () => {
    openingThread.current?.abort()
    openingThread.current = null
  }, [locationKey, organizationPublicId, projectPublicId, userId])

  async function selectReadyThread(hash: string) {
    if (openingThread.current) return
    const controller = new AbortController()
    openingThread.current = controller
    setSelection({ locationKey, pending: hash })
    const nextScope = { ...scope, sessionHash: canonicalSessionHash(hash) }
    const stillSelecting = () => !controller.signal.aborted
      && queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)?.user.id === userId
    function openRoomRoute() {
      onSelect?.(false)
      navigate(projectChatRoute(nextScope))
    }

    let failure: string | undefined
    try {
      const chats = await queryClient.fetchQuery({
        queryKey: projectSessionChatsQueryKey(nextScope),
        queryFn: () => listProjectSessionChats(nextScope),
        staleTime: 0,
      })
      if (!stillSelecting()) return
      const chat = firstOpenProjectSessionChat(chats.items)
      if (!chat) {
        openRoomRoute()
        return
      }

      const target = { ...nextScope, chatHash: chat.chatHash }
      const nextAccount = await activateProjectSession({ ...target, signal: controller.signal })
      if (!stillSelecting()) return
      if (nextAccount.user.id !== userId || !isActiveProjectChat(nextAccount, target)) {
        throw new Error('PDO could not confirm the selected chat.')
      }
      const contextKey = QUERY_KEYS.projectActiveContext(organizationPublicId, projectPublicId, target.sessionHash)
      queryClient.setQueryData(contextKey, nextAccount)
      onSelect?.(false)
      navigate(projectSessionChatRoute(target), {
        state: { pdoThreadAdmissionAt: queryClient.getQueryState(contextKey)?.dataUpdatedAt },
      })
    } catch (error) {
      if (!stillSelecting()) return
      if (error instanceof PdoApiError && error.status === 404) {
        openRoomRoute()
        return
      }
      failure = errorMessage(error)
    } finally {
      if (openingThread.current === controller) {
        openingThread.current = null
        setSelection(failure ? { locationKey, error: failure } : undefined)
      }
    }
  }

  return (
    <nav aria-label="Project threads" className="pdo-thread-list" data-testid="chat-history-panel" onKeyDown={onClose ? event => {
      if (event.key === 'Escape') { event.preventDefault(); onClose() }
    } : undefined}>
      <header className="pdo-thread-list-header">
        {onClose && <Button aria-label="Hide project threads" size="icon-sm" variant="ghost" onClick={onClose}>
          <IconLayoutSidebarLeftCollapse aria-hidden="true" className="size-4" />
        </Button>}
        <h2>{archived ? 'Archived threads' : 'Threads'}</h2>
        <Link className="ml-auto shrink-0 rounded px-2 py-1 text-xs hover:bg-muted" to={alternateView}>
          {archived ? 'Active threads' : 'Archived'}
        </Link>
        {canCreate && <Button aria-label="New thread" title="New thread" className="pdo-thread-new-button h-7 gap-1 bg-foreground px-2 text-background hover:bg-foreground/85" disabled={createChat.isPending} size="sm" type="button"
          onClick={() => createChat.mutate(scope, { onSuccess: () => onSelect?.(false) })}>
          <IconPlus aria-hidden="true" className="size-3.5" /><span className="pdo-thread-new-label">New thread</span>
        </Button>}
      </header>
      <div className="pdo-thread-search">
        <IconSearch aria-hidden="true" className="size-4 shrink-0" />
        <input ref={searchInput} aria-label="Search thread titles" placeholder="Search threads…" value={search}
          onChange={event => { setSearch(event.target.value); scrollPane.current?.scrollTo(0, 0) }} />
        {search && <button aria-label="Clear thread search" type="button" onClick={() => { setSearch(''); searchInput.current?.focus() }}>
          <IconX aria-hidden="true" className="size-3.5" />
        </button>}
      </div>
      <div ref={scrollPane} className="pdo-thread-list-body" data-testid="conversation-history-list">
        {projectLabel && <h3 className="pdo-thread-group"><IconFolder aria-hidden="true" className="size-4" /><span className="pdo-thread-group-name">{projectLabel}</span>
          {!query && !hasNextPage && recent.isSuccess && <span className="pdo-thread-group-count">{conversations.length}</span>}</h3>}
        {!archived && projects.isError && <p role="alert">
          Could not check the project folder. <button type="button" onClick={() => void projects.refetch()}>Retry</button>
        </p>}
        {!archived && !projects.isError && status && folderPrerequisites[status] && <p role="status">
          {folderPrerequisites[status]}{' '}
          {folderAction && <Link className="underline" to={`${organizationProjectsRoute(scope)}?${new URLSearchParams({ attach: projectPublicId })}`}>{folderAction}</Link>}
        </p>}
        {recent.isPending && <p role="status">Loading threads…</p>}
        {recent.isError && <p role="alert">{errorMessage(recent.error)} <button type="button" onClick={() => void recent.refetch()}>Retry</button></p>}
        {createChat.isError && <p role="alert">{errorMessage(createChat.error)}</p>}
        {restore.isError && <p role="alert">{errorMessage(restore.error)}</p>}
        {currentSelection?.error && <p role="alert">Could not open thread. {currentSelection.error}</p>}
        {!recent.isPending && !recent.isError && !conversations.length && <p role="status">
          {recent.isFetchingNextPage ? 'Searching threads…' : query ? 'No matching threads' : archived ? 'No archived threads yet' : 'No chats yet'}
        </p>}
        <ul>
          {conversations.map(row => {
            const selected = canonicalSessionHash(row.id) === active
            const title = (selected ? currentTitle?.trim() : '') || row.title?.trim() || 'Untitled chat'
            const date = new Date(row.updated_at || row.created_at)
            const preview = selected && currentPreview ? currentPreview : row.selected_branch
            const rowContent = <>
              <span className="pdo-thread-avatar" aria-hidden="true"><IconMessageCircle className="size-4" /></span>
              <span className="pdo-thread-row-content min-w-0 flex-1">
                <span className="pdo-thread-row-top flex items-center gap-2"><span className="pdo-thread-row-title truncate text-sm font-medium">{title}</span>
                  {Number.isFinite(date.getTime()) && <time className="pdo-thread-row-time ml-auto shrink-0 text-xs text-muted-foreground" dateTime={date.toISOString()}>{updatedFormat.format(date)}</time>}
                </span>
                {preview && <span className="pdo-thread-row-preview mt-0.5 block truncate text-xs text-muted-foreground">{preview}</span>}
              </span>
            </>
            return <li key={row.id}>
              {archived ? <button type="button" className="pdo-thread-row w-full text-left"
                aria-label={`Restore ${title}`} disabled={restore.isPending} onClick={() => restore.mutate(row.id)}>
                {rowContent}
                <span className="shrink-0 text-xs text-muted-foreground">Restore</span>
              </button> : !canOpen ? <div className="pdo-thread-row">{rowContent}</div> : <Link className="pdo-thread-row" aria-current={selected ? 'page' : undefined} aria-busy={currentSelection?.pending === row.id || undefined} data-session-hash={row.id}
                to={projectChatRoute({ ...scope, sessionHash: row.id }) + fileSearch}
                onClick={event => {
                  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
                  if (!selected && !fileView && status === 'ready' && userId) {
                    event.preventDefault()
                    void selectReadyThread(row.id)
                    return
                  }
                  if (selected && !fileView) event.preventDefault()
                  onSelect?.(selected)
                }}>
                {rowContent}
                {currentSelection?.pending === row.id && <Spinner aria-label="Opening thread" className="size-3.5 shrink-0" />}
              </Link>}
            </li>
          })}
        </ul>
        {hasNextPage && !query && <Button size="sm" variant="ghost" disabled={recent.isFetchingNextPage} onClick={() => void fetchNextPage()}>More threads</Button>}
      </div>
      {team}
    </nav>
  )
}
