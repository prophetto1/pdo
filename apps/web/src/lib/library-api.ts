import { pdoFetch, pdoJson } from '@/lib/pdo-api'

export type LibraryAsset = {
  id: string
  organization_public_id: string
  filename: string
  mime_type: string
  byte_size: number
  project_id: string
  source_type: string
  source_chat_session_hash: string | null
  source_chat_session_title: string | null
  source_artifact_id: string | null
  checksum_sha256: string | null
  status: string
  created_at: string | null
  updated_at: string | null
}

export type LibraryAssetList = {
  items: LibraryAsset[]
}

export type LibraryUploadTarget = {
  url: string
  method: string
  headers: Record<string, string>
  kind: string
}

export type LibraryUploadReservation = {
  reservation_id: string
  organization_public_id: string
  filename: string
  mime_type: string
  expected_bytes: number
  project_id: string
  source_type: string
  source_chat_session_hash?: string | null
  source_chat_session_title?: string | null
  source_artifact_id: string | null
  status: string
  expires_at: string | null
  created_at: string | null
  updated_at: string | null
  upload: LibraryUploadTarget
}

export type LibraryAssetDownload = {
  download_url: string
  filename: string
  mime_type: string
  byte_size: number
  expires_in_seconds: number
}

export type LibraryUploadConfig = {
  max_file_bytes: number
  max_files_per_batch: number
  presign_expires_seconds: number
  accepted_mime_types: string[]
  accepted_extensions: string[]
  storage_kind: string
}

export type LibraryUploadProgress = {
  loaded: number
  total: number
  percent: number
}

export type LibraryUploadOptions = {
  sourceType?: string
  sourceChatSessionHash?: string | null
  sourceArtifactId?: string | null
  checksumSha256?: string | null
  signal?: AbortSignal
  onProgress?: (progress: LibraryUploadProgress) => void
}

export class LibraryUploadAbortError extends Error {
  constructor() {
    super('Upload cancelled.')
    this.name = 'LibraryUploadAbortError'
  }
}

function encodeSegment(value: string) {
  return encodeURIComponent(value)
}

function projectLibraryApiPath(
  organizationPublicId: string,
  projectPublicId: string,
  suffix: string,
) {
  return `/api/o/${encodeSegment(organizationPublicId)}/projects/${encodeSegment(
    projectPublicId,
  )}/library${suffix}`
}

export function listLibraryAssets(
  organizationPublicId: string,
  projectPublicId: string,
  options: {
    category?: 'all' | 'files' | 'artifacts'
  } = {},
) {
  const params = new URLSearchParams()
  if (options.category && options.category !== 'all') {
    params.set('category', options.category)
  }
  const query = params.toString()
  return pdoJson<LibraryAssetList>(
    projectLibraryApiPath(
      organizationPublicId,
      projectPublicId,
      `/assets${query ? `?${query}` : ''}`,
    ),
  )
}

export function getLibraryUploadConfig(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<LibraryUploadConfig>(
    projectLibraryApiPath(organizationPublicId, projectPublicId, '/uploads/config'),
  )
}

export function reserveLibraryUpload(
  organizationPublicId: string,
  projectPublicId: string,
  payload: {
    filename: string
    mime_type: string
    expected_bytes: number
    source_type?: string
    source_chat_session_hash?: string | null
    source_artifact_id?: string | null
  },
) {
  return pdoJson<LibraryUploadReservation>(
    projectLibraryApiPath(organizationPublicId, projectPublicId, '/uploads'),
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

export function completeLibraryUpload(
  organizationPublicId: string,
  projectPublicId: string,
  reservationId: string,
  checksumSha256?: string | null,
) {
  return pdoJson<{ asset: LibraryAsset }>(
    projectLibraryApiPath(
      organizationPublicId,
      projectPublicId,
      `/uploads/${encodeSegment(reservationId)}/complete`,
    ),
    {
      method: 'POST',
      body: JSON.stringify({ checksum_sha256: checksumSha256 ?? null }),
    },
  )
}

export function cancelLibraryUpload(
  organizationPublicId: string,
  projectPublicId: string,
  reservationId: string,
) {
  return pdoJson<{ reservation_id: string; status: string }>(
    projectLibraryApiPath(
      organizationPublicId,
      projectPublicId,
      `/uploads/${encodeSegment(reservationId)}`,
    ),
    {
      method: 'DELETE',
    },
  )
}

export function createLibraryAssetDownloadUrl(
  organizationPublicId: string,
  projectPublicId: string,
  assetId: string,
) {
  return pdoJson<LibraryAssetDownload>(
    projectLibraryApiPath(
      organizationPublicId,
      projectPublicId,
      `/assets/${encodeSegment(assetId)}/download-url`,
    ),
    {
      method: 'POST',
    },
  )
}

export function fetchLibraryAssetContent(
  organizationPublicId: string,
  projectPublicId: string,
  assetId: string,
  signal?: AbortSignal,
) {
  return pdoFetch(
    projectLibraryApiPath(
      organizationPublicId,
      projectPublicId,
      `/assets/${encodeSegment(assetId)}/content`,
    ),
    {
      method: 'GET',
      signal,
    },
  )
}

export async function uploadFileToLibrary(
  organizationPublicId: string,
  projectPublicId: string,
  file: File,
  options: LibraryUploadOptions = {},
) {
  return uploadFileToLibraryWithProgress(
    organizationPublicId,
    projectPublicId,
    file,
    options,
  )
}

export async function uploadFileToLibraryWithProgress(
  organizationPublicId: string,
  projectPublicId: string,
  file: File,
  options: LibraryUploadOptions = {},
) {
  throwIfAborted(options.signal)
  const reservation = await reserveLibraryUpload(organizationPublicId, projectPublicId, {
    filename: file.name,
    mime_type: file.type || 'application/octet-stream',
    expected_bytes: file.size,
    source_type: options.sourceType ?? 'manual',
    source_chat_session_hash: options.sourceChatSessionHash ?? null,
    source_artifact_id: options.sourceArtifactId ?? null,
  })

  try {
    throwIfAborted(options.signal)
    await uploadToPresignedTargetWithProgress(reservation.upload, file, {
      signal: options.signal,
      onProgress: options.onProgress,
    })
    throwIfAborted(options.signal)
    return await completeLibraryUpload(
      organizationPublicId,
      projectPublicId,
      reservation.reservation_id,
      options.checksumSha256 ?? null,
    )
  } catch (error) {
    try {
      await cancelLibraryUpload(
        organizationPublicId,
        projectPublicId,
        reservation.reservation_id,
      )
    } catch {
      // The original upload failure is the primary signal for the caller.
    }
    throw error
  }
}

function throwIfAborted(signal?: AbortSignal) {
  if (signal?.aborted) {
    throw new LibraryUploadAbortError()
  }
}

function uploadToPresignedTargetWithProgress(
  target: LibraryUploadTarget,
  file: File,
  options: {
    signal?: AbortSignal
    onProgress?: (progress: LibraryUploadProgress) => void
  },
) {
  return new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    let settled = false

    function cleanup() {
      options.signal?.removeEventListener('abort', abortUpload)
    }

    function settle(callback: () => void) {
      if (settled) return
      settled = true
      cleanup()
      callback()
    }

    function abortUpload() {
      xhr.abort()
    }

    if (options.signal?.aborted) {
      reject(new LibraryUploadAbortError())
      return
    }

    options.signal?.addEventListener('abort', abortUpload, { once: true })
    xhr.open(target.method || 'PUT', target.url)

    Object.entries(target.headers || {}).forEach(([name, value]) => {
      xhr.setRequestHeader(name, value)
    })

    xhr.upload.onprogress = (event) => {
      const total = event.lengthComputable ? event.total : file.size
      const loaded = event.loaded
      const percent = total > 0 ? Math.min(100, Math.round((loaded / total) * 100)) : 0
      options.onProgress?.({ loaded, total, percent })
    }

    xhr.onload = () => {
      settle(() => {
        if (xhr.status >= 200 && xhr.status < 300) {
          options.onProgress?.({ loaded: file.size, total: file.size, percent: 100 })
          resolve()
          return
        }
        reject(new Error(`Upload failed (${xhr.status})`))
      })
    }

    xhr.onerror = () => {
      settle(() => reject(new Error('Upload failed.')))
    }

    xhr.onabort = () => {
      settle(() => reject(new LibraryUploadAbortError()))
    }

    xhr.send(file)
  })
}
