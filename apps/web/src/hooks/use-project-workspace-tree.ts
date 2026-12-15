import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { QUERY_KEYS } from '@/lib/query-policy'
import type { ClientSessionScope } from '@/lib/session-scope'
import { getProjectWorkspaceTree, type WorkspaceAuthorityFields, type WorkspaceTree } from '@/lib/workspace-api'
import { WorkspaceTreeProtocolError } from '@/lib/workspace-tree-stream'

type Progress = {
  identity: string; at: number; tree?: WorkspaceTree
  state: 'loading' | 'complete' | 'partial' | 'canceled' | 'error'
}

/** Keep incomplete pages local; only the final response enters the shared query cache. */
export function useProjectWorkspaceTree(scope: ClientSessionScope, active: boolean, authority?: WorkspaceAuthorityFields) {
  const client = useQueryClient()
  const key = useMemo(() => QUERY_KEYS.projectWorkspace.tree(scope),
    [scope.organizationPublicId, scope.projectPublicId, scope.sessionHash])
  const scopeKey = JSON.stringify(key)
  const identity = `${scopeKey}\u0000${authority?.repository_public_id ?? ''}\u0000${authority?.repository_attachment_public_id ?? ''}`
  const generation = useRef(0)
  const current = useRef({ identity, active })
  current.current = { identity, active }
  const [progress, setProgress] = useState<Progress | null>(null)
  const [pausedIdentity, setPausedIdentity] = useState<string | null>(null)
  const matchesAuthority = (tree?: WorkspaceTree) => !tree || !authority || (
    tree.repository_public_id === authority.repository_public_id
      && tree.repository_attachment_public_id === authority.repository_attachment_public_id
  )
  const query = useQuery({
    queryKey: key, enabled: active && pausedIdentity !== identity,
    refetchOnWindowFocus: false, staleTime: 60_000, retry: false,
    queryFn: async ({ signal }) => {
      const token = ++generation.current
      const stillCurrent = () => generation.current === token && current.current.identity === identity
        && current.current.active && !signal.aborted
      setProgress({ identity, state: 'loading', at: Date.now() })
      try {
        const tree = await getProjectWorkspaceTree(scope, signal, value => {
          if (!stillCurrent()) throw new DOMException('Repository request superseded.', 'AbortError')
          if (!matchesAuthority(value.tree)) throw new WorkspaceTreeProtocolError(
            'Repository attachment changed. Refresh the workspace.', 'workspace_authority_changed')
          setProgress({ identity, tree: value.tree, at: Date.now(), state: value.complete ? 'complete' : 'loading' })
        })
        if (!stillCurrent()) throw new DOMException('Repository request superseded.', 'AbortError')
        setProgress({ identity, tree, at: Date.now(), state: tree.truncated ? 'partial' : 'complete' })
        return tree
      } catch (error) {
        if (generation.current === token && current.current.identity === identity) {
          setProgress(previous => ({ identity, tree: previous?.identity === identity ? previous.tree : undefined,
            at: Date.now(), state: signal.aborted ? 'canceled' : 'error' }))
        }
        throw error
      }
    },
  })
  const stop = useCallback(() => {
    generation.current += 1
    setPausedIdentity(identity)
    setProgress(previous => ({ identity, at: Date.now(), state: 'canceled',
      tree: previous?.identity === identity ? previous.tree : undefined }))
    void client.cancelQueries({ queryKey: key, exact: true })
  }, [client, identity, key])
  const previousIdentity = useRef(identity)
  useEffect(() => {
    if (previousIdentity.current === identity) return
    previousIdentity.current = identity
    generation.current += 1
    void client.cancelQueries({ queryKey: key, exact: true }).then(() => {
      if (current.current.identity === identity && current.current.active) {
        void client.invalidateQueries({ queryKey: key, exact: true })
      }
    })
  }, [client, identity, key])
  const previouslyActive = useRef(active)
  useEffect(() => {
    if (previouslyActive.current && !active) stop()
    if (!previouslyActive.current && active) {
      setPausedIdentity(null)
      void client.invalidateQueries({ queryKey: key, exact: true })
    }
    previouslyActive.current = active
  }, [active, client, key, stop])
  useEffect(() => () => {
    generation.current += 1
    void client.cancelQueries({ queryKey: key, exact: true })
  }, [client, key])
  const retry = useCallback(() => {
    setPausedIdentity(null)
    void query.refetch()
  }, [query.refetch])
  const visibleProgress = progress?.identity === identity ? progress : null
  const cachedIsNewer = Boolean(query.data && query.dataUpdatedAt > (visibleProgress?.at ?? 0))
  const candidate = !cachedIsNewer && visibleProgress?.tree ? visibleProgress.tree : query.data
  const code = (query.error as { code?: string } | null)?.code
  const status = (query.error as { status?: number } | null)?.status
  const denied = status === 401 || status === 403 || status === 404 || code === 'workspace_authority_changed'
  const data = !denied && matchesAuthority(candidate) ? candidate : undefined
  const loadState = query.isFetching ? 'loading' : cachedIsNewer ? (data?.truncated ? 'partial' : 'complete')
    : visibleProgress?.state ?? (data ? (data.truncated ? 'partial' : 'complete') : 'loading')
  return { ...query, data, stop, retry, loadState,
    isLoading: query.isFetching && !data,
  }
}
