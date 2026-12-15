'use client'

import { useCallback, useMemo } from 'react'
import { useLocation, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { organizationProjectScopeForPathAndAccount } from '@/lib/workspace-path'

export const WORKSPACE_SEARCH_OPEN_PARAM = 'search'
export const WORKSPACE_SEARCH_QUERY_PARAM = 'q'

function searchParamsWithOpen(
  params: URLSearchParams,
  options?: { query?: string; open?: boolean },
) {
  const next = new URLSearchParams(params)
  const shouldOpen = options?.open ?? true

  if (shouldOpen) {
    next.set(WORKSPACE_SEARCH_OPEN_PARAM, '1')
  } else {
    next.delete(WORKSPACE_SEARCH_OPEN_PARAM)
    next.delete(WORKSPACE_SEARCH_QUERY_PARAM)
    return next
  }

  const query = options?.query?.trim()
  if (query) {
    next.set(WORKSPACE_SEARCH_QUERY_PARAM, query)
  } else {
    next.delete(WORKSPACE_SEARCH_QUERY_PARAM)
  }

  return next
}

export function useWorkspaceSearch() {
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const { account } = useAuth()

  const resolvedScope = useMemo(
    () => organizationProjectScopeForPathAndAccount(location.pathname, {
      organizationPublicId: account?.organization?.public_id,
      projectPublicId: account?.project?.project_id,
    }),
    [
      account?.organization?.public_id,
      account?.project?.project_id,
      location.pathname,
    ],
  )
  const organizationPublicId = resolvedScope?.organizationPublicId ?? null
  const projectPublicId = resolvedScope?.projectPublicId ?? null

  const isOpen =
    searchParams.get(WORKSPACE_SEARCH_OPEN_PARAM) === '1' ||
    searchParams.has(WORKSPACE_SEARCH_QUERY_PARAM)
  const query = searchParams.get(WORKSPACE_SEARCH_QUERY_PARAM) ?? ''

  const open = useCallback(
    (options?: { query?: string }) => {
      setSearchParams(
        (current) => searchParamsWithOpen(current, { open: true, query: options?.query }),
        { replace: true },
      )
    },
    [setSearchParams],
  )

  const close = useCallback(() => {
    setSearchParams((current) => searchParamsWithOpen(current, { open: false }), {
      replace: true,
    })
  }, [setSearchParams])

  const setQuery = useCallback(
    (value: string) => {
      setSearchParams(
        (current) => searchParamsWithOpen(current, { open: true, query: value }),
        { replace: true },
      )
    },
    [setSearchParams],
  )

  return {
    close,
    isOpen,
    open,
    query,
    setQuery,
    organizationPublicId,
    projectPublicId,
  }
}
