import { useCallback, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  getImageDockLocation,
  imageDockWebSocketUrl,
  listImageDockItems,
  pickImageDockFolder,
  resetImageDockFolder,
} from '@/lib/image-dock-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import type { ClientSessionScope } from '@/lib/session-scope'

type ImageWatchState = 'closed' | 'connecting' | 'open' | 'unavailable'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

export function useImageDock(scope: ClientSessionScope) {
  const queryClient = useQueryClient()
  const [watchState, setWatchState] = useState<ImageWatchState>('connecting')
  const [watchMessage, setWatchMessage] = useState<string | null>(null)
  const [watchRetryNonce, setWatchRetryNonce] = useState(0)
  const locationKey = useMemo(
    () => QUERY_KEYS.imageDock.location(scope),
    [scope.organizationPublicId, scope.projectPublicId],
  )
  const locationQuery = useQuery({
    queryKey: locationKey,
    queryFn: () => getImageDockLocation(scope),
    ...QUERY_POLICY.live,
  })
  const locationAvailable = locationQuery.data?.availability === 'available'
  const hostRevision = locationQuery.data?.host_revision ?? 'unresolved-host'
  const locationRevision = locationQuery.data?.location_revision ?? 'unresolved-location'
  const inventoryKey = useMemo(
    () => QUERY_KEYS.imageDock.inventory(scope, hostRevision, locationRevision),
    [
      hostRevision,
      locationRevision,
      scope.organizationPublicId,
      scope.projectPublicId,
      scope.sessionHash,
    ],
  )
  const inventoryQuery = useQuery({
    queryKey: inventoryKey,
    queryFn: () => listImageDockItems(scope),
    enabled: locationAvailable && hostRevision !== 'unresolved-host',
    ...QUERY_POLICY.live,
  })

  const clearInventory = useCallback(() => {
    queryClient.removeQueries({ queryKey: inventoryKey, exact: true })
  }, [inventoryKey, queryClient])

  const clearScope = useCallback(() => {
    queryClient.removeQueries({ queryKey: inventoryKey, exact: true })
    queryClient.removeQueries({ queryKey: locationKey, exact: true })
  }, [inventoryKey, locationKey, queryClient])

  const refreshQueries = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: locationKey, exact: true }),
      queryClient.invalidateQueries({ queryKey: inventoryKey, exact: true }),
    ])
  }, [inventoryKey, locationKey, queryClient])

  const refresh = useCallback(async () => {
    await refreshQueries()
    setWatchRetryNonce((nonce) => nonce + 1)
  }, [refreshQueries])

  const pickMutation = useMutation({
    mutationFn: () => pickImageDockFolder(scope),
    onSuccess: async (result) => {
      queryClient.setQueryData(locationKey, result.location)
      if (!result.cancelled) {
        clearInventory()
        await queryClient.invalidateQueries({ queryKey: inventoryKey, exact: true })
      }
    },
  })
  const resetMutation = useMutation({
    mutationFn: () => resetImageDockFolder(scope),
    onSuccess: async (location) => {
      queryClient.setQueryData(locationKey, location)
      clearInventory()
      await queryClient.invalidateQueries({ queryKey: inventoryKey, exact: true })
    },
  })

  useEffect(() => {
    if (typeof window === 'undefined') return
    let disposed = false
    let socket: WebSocket | null = null
    let reconnectTimer: number | null = null
    let reconnectAttempt = 0
    let nativeWatcherUnavailable = false

    const scheduleReconnect = () => {
      if (disposed || reconnectTimer !== null) return
      const delay = Math.min(10_000, 250 * (2 ** Math.min(reconnectAttempt, 6)))
      reconnectAttempt += 1
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = null
        connect()
      }, delay)
    }

    const connect = () => {
      if (disposed) return
      setWatchState('connecting')
      const nextSocket = new WebSocket(imageDockWebSocketUrl(scope))
      socket = nextSocket

      nextSocket.addEventListener('open', () => {
        if (disposed) return
        setWatchState('connecting')
        setWatchMessage(null)
      })
      nextSocket.addEventListener('message', (event) => {
        if (disposed) return
        let payload: unknown
        try {
          payload = JSON.parse(event.data)
        } catch {
          return
        }
        if (!isRecord(payload) || typeof payload.type !== 'string') return
        if (payload.type === 'image_watch_ready') {
          reconnectAttempt = 0
          setWatchState('open')
          setWatchMessage(null)
          clearInventory()
          void refreshQueries()
          return
        }
        if (payload.type === 'image_inventory_changed') {
          void refreshQueries()
          return
        }
        if (payload.type === 'image_location_changed') {
          clearInventory()
          void refreshQueries()
          nextSocket.close(4000, 'image location changed')
          return
        }
        if (payload.type === 'image_watch_unavailable') {
          const data = isRecord(payload.data) ? payload.data : null
          const reason = typeof data?.reason === 'string' ? data.reason : ''
          setWatchState('unavailable')
          if (reason === 'folder_unavailable') {
            clearInventory()
            setWatchMessage(null)
            void refreshQueries()
            return
          }
          nativeWatcherUnavailable = true
          void refreshQueries()
          setWatchMessage('Live folder updates are unavailable. Use Refresh to retry.')
          nextSocket.close(4001, 'native image watcher unavailable')
        }
      })
      nextSocket.addEventListener('close', (event) => {
        if (disposed) return
        if (nativeWatcherUnavailable) return
        if (event.code === 4003 || event.code === 4004) {
          clearScope()
          setWatchState('unavailable')
          setWatchMessage('Live updates are unavailable for this session.')
          return
        }
        setWatchState('closed')
        scheduleReconnect()
      })
      nextSocket.addEventListener('error', () => {
        if (disposed) return
        setWatchState('unavailable')
        setWatchMessage('The Image dock connection was interrupted. Reconnecting...')
      })
    }

    connect()
    return () => {
      disposed = true
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
      if (socket && socket.readyState < WebSocket.CLOSING) socket.close()
    }
  }, [
    clearInventory,
    clearScope,
    refreshQueries,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    watchRetryNonce,
  ])

  return {
    inventory: inventoryQuery.data,
    inventoryError: inventoryQuery.error,
    isInventoryLoading: inventoryQuery.isLoading,
    isLocationLoading: locationQuery.isLoading,
    isResetting: resetMutation.isPending,
    isSelecting: pickMutation.isPending,
    location: locationQuery.data,
    locationError: locationQuery.error,
    pickError: pickMutation.error,
    refresh,
    refreshInventory: refreshQueries,
    resetError: resetMutation.error,
    resetFolder: resetMutation.mutateAsync,
    selectFolder: pickMutation.mutateAsync,
    watchMessage,
    watchState,
  }
}
