import { pdoApiUrl, pdoJson } from '@/lib/pdo-api'
import type { ClientSessionScope } from '@/lib/session-scope'

export type ImageDockLocation = {
  feature: 'image'
  source: 'project_root' | 'override'
  location_kind: 'project_relative' | 'external'
  availability: 'available' | 'unavailable'
  display_name: string
  display_path: string | null
  resettable: boolean
  location_id: string | null
  location_revision: string
  host_revision: string
}

export type ImageDockItem = {
  image_id: string
  name: string
  media_type: string
  byte_size: number
  modified_at: number
  readable: boolean
}

export type ImageDockInventory = {
  location: ImageDockLocation
  items: ImageDockItem[]
}

export type ImageDockPickResult = {
  cancelled: boolean
  location: ImageDockLocation
}

function projectImageLocationPath(scope: ClientSessionScope) {
  return `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/dock-locations/image`
}

function sessionImageItemsPath(scope: ClientSessionScope) {
  return `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/sessions/${encodeURIComponent(scope.sessionHash)}/image/items`
}

export function getImageDockLocation(scope: ClientSessionScope) {
  return pdoJson<ImageDockLocation>(projectImageLocationPath(scope))
}

export function pickImageDockFolder(scope: ClientSessionScope) {
  return pdoJson<ImageDockPickResult>(`${projectImageLocationPath(scope)}/pick`, {
    method: 'POST',
  })
}

export function resetImageDockFolder(scope: ClientSessionScope) {
  return pdoJson<ImageDockLocation>(projectImageLocationPath(scope), {
    method: 'DELETE',
  })
}

export function listImageDockItems(scope: ClientSessionScope) {
  return pdoJson<ImageDockInventory>(sessionImageItemsPath(scope))
}

export function imageDockContentUrl(
  scope: ClientSessionScope,
  imageId: string,
  locationRevision: string,
) {
  const path = `${sessionImageItemsPath(scope)}/${encodeURIComponent(imageId)}/content`
  return pdoApiUrl(`${path}?location_revision=${encodeURIComponent(locationRevision)}`)
}

export function imageDockWebSocketUrl(scope: ClientSessionScope) {
  if (typeof window === 'undefined') {
    throw new Error('Image dock WebSocket resolution requires a browser origin.')
  }
  const url = new URL(
    pdoApiUrl(`/ws/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/sessions/${encodeURIComponent(scope.sessionHash)}/image`),
    window.location.origin,
  )
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}
