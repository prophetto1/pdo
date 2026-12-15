'use client'

import { useDeferredValue, useEffect, useMemo } from 'react'
import { useNavigate } from 'react-router'
import { useQuery } from '@tanstack/react-query'

import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandShortcut,
} from '@/components/ui/command'
import { useAuth } from '@/components/auth/AuthProvider'
import { useWorkspaceSearch } from '@/hooks/use-workspace-search'
import { listRecentConversations } from '@/lib/home-start-api'
import { listLibraryAssets } from '@/lib/library-api'
import { listProjects } from '@/lib/projects-client'
import { QUERY_POLICY } from '@/lib/query-policy'
import { filterAndSort } from '@/lib/search/filter-and-sort'
import {
  buildWorkspaceSearchIndex,
  groupWorkspaceSearchItems,
} from '@/lib/search/search-providers'

export function WorkspaceSearchDialog() {
  const navigate = useNavigate()
  const { account } = useAuth()
  const {
    close,
    isOpen,
    query,
    setQuery,
    organizationPublicId,
    projectPublicId,
  } = useWorkspaceSearch()
  const deferredQuery = useDeferredValue(query)
  const hasOrganizationScope = Boolean(organizationPublicId)
  const hasProjectScope = Boolean(organizationPublicId && projectPublicId)
  const recentQuery = useQuery({
    enabled: isOpen && hasProjectScope,
    queryKey: ['home-start', 'recent-conversations', 'search', organizationPublicId, projectPublicId, 25],
    queryFn: () => listRecentConversations(25, undefined, {
      organizationPublicId: organizationPublicId as string,
      projectPublicId: projectPublicId as string,
    }),
    ...QUERY_POLICY.live,
  })
  const libraryQuery = useQuery({
    enabled: isOpen && hasProjectScope,
    queryKey: ['library', 'assets', organizationPublicId, projectPublicId],
    queryFn: () => listLibraryAssets(
      organizationPublicId as string,
      projectPublicId as string,
    ),
    ...QUERY_POLICY.live,
  })
  const projectsQuery = useQuery({
    enabled: isOpen && hasOrganizationScope,
    queryKey: ['organization-projects', organizationPublicId],
    queryFn: () => listProjects(organizationPublicId as string),
    ...QUERY_POLICY.live,
  })
  const groupedItems = useMemo(() => {
    if (!organizationPublicId || !projectPublicId) {
      return []
    }
    const items = buildWorkspaceSearchIndex({
      account,
      libraryAssets: libraryQuery.data?.items,
      projects: projectsQuery.data?.items,
      recentConversations: recentQuery.data?.items,
      organizationPublicId,
      projectPublicId,
    })
    const filtered = filterAndSort(
      items,
      (item) => `${item.label} ${item.subtitle ?? ''} ${item.keywords}`,
      deferredQuery,
    )
    return groupWorkspaceSearchItems(filtered)
  }, [
    account,
    deferredQuery,
    libraryQuery.data?.items,
    projectsQuery.data?.items,
    recentQuery.data?.items,
    organizationPublicId,
    projectPublicId,
  ])

  useEffect(() => {
    if (!isOpen) return
    const frame = window.requestAnimationFrame(() => {
      const input = document.querySelector<HTMLInputElement>('[data-slot="command-input"]')
      input?.focus()
    })
    return () => window.cancelAnimationFrame(frame)
  }, [isOpen])

  function selectHref(href: string) {
    close()
    navigate(href)
  }

  return (
    <CommandDialog
      description="Search organization and project navigation, agents, sessions, and library assets."
      onOpenChange={(open) => {
        if (!open) close()
      }}
      open={isOpen}
      shouldFilter={false}
      title="Search project"
    >
      <CommandInput
        onValueChange={setQuery}
        placeholder="Search navigation, agents, projects, sessions, library..."
        value={query}
      />
      <CommandList>
        <CommandEmpty>No results found.</CommandEmpty>
        {groupedItems.map((group) => (
          <CommandGroup heading={group.heading} key={group.heading}>
            {group.items.map((item) => {
              const Icon = item.icon
              return (
                <CommandItem
                  key={item.id}
                  onSelect={() => selectHref(item.href)}
                  value={`${item.label} ${item.subtitle ?? ''} ${item.keywords}`}
                >
                  <Icon className="size-4 text-muted-foreground" />
                  <span className="min-w-0 flex-1 truncate">{item.label}</span>
                  {item.subtitle ? (
                    <span className="truncate text-xs text-muted-foreground">{item.subtitle}</span>
                  ) : null}
                </CommandItem>
              )
            })}
          </CommandGroup>
        ))}
      </CommandList>
      <div className="border-t border-border px-3 py-2 text-xs text-muted-foreground">
        <CommandShortcut className="mr-2">Esc</CommandShortcut>
        close
        <CommandShortcut className="mx-2">⌘K</CommandShortcut>
        toggle
      </div>
    </CommandDialog>
  )
}
