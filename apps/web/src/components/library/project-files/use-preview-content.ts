import { useEffect, useRef, useState } from 'react'
import { fetchLibraryAssetContent, type LibraryAsset } from '@/lib/library-api'
import type { FileKind } from './file-types'
import {
  MAX_BINARY_PREVIEW_BYTES,
  MAX_TEXT_BYTES,
  rasterImageMime,
  type LoadStrategy,
} from './preview-load'

/* Adapted from OpenAgents workspace/frontend/components/files/use-preview-content.ts
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 is read-only: bytes come from PDO's project-authorized content GET with
 * AbortController; there is no draft/save/edit flow. Object URLs are revoked
 * when replaced or unmounted and the received byte count must match the
 * asset's recorded size. See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

export type PreviewScope = {
  organizationPublicId: string
  projectPublicId: string
}

export function usePreviewContent(
  scope: PreviewScope,
  asset: LibraryAsset | undefined,
  kind: FileKind,
  strategy: LoadStrategy,
) {
  const [content, setContent] = useState<string | null>(null)
  const [blobUrl, setBlobUrl] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /** Key of the asset/strategy whose bytes are currently in state, so a
   * re-render of the same open file does not blank the preview to a spinner. */
  const loadedRef = useRef<string | null>(null)
  const blobRef = useRef<string | null>(null)
  const { organizationPublicId, projectPublicId } = scope

  useEffect(() => {
    const loadKey = asset ? `${asset.id}:${strategy}` : null
    if (loadKey && loadedRef.current === loadKey) return
    loadedRef.current = null
    setContent(null)
    setError(null)
    if (blobRef.current) {
      URL.revokeObjectURL(blobRef.current)
      blobRef.current = null
    }
    setBlobUrl(null)

    if (!asset || (strategy !== 'text' && strategy !== 'blob')) {
      setLoading(false)
      return
    }

    if (strategy === 'text' && asset.byte_size > MAX_TEXT_BYTES) {
      setError('This file is too large to preview — download it to open it.')
      setLoading(false)
      return
    }
    if (strategy === 'blob' && asset.byte_size > MAX_BINARY_PREVIEW_BYTES) {
      setError('This file is too large to preview — download it to open it.')
      setLoading(false)
      return
    }

    const abort = new AbortController()
    let cancelled = false
    setLoading(true)

    void (async () => {
      try {
        const response = await fetchLibraryAssetContent(
          organizationPublicId,
          projectPublicId,
          asset.id,
          abort.signal,
        )
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        if (strategy === 'text') {
          const buffer = await response.arrayBuffer()
          if (cancelled || abort.signal.aborted) return
          if (buffer.byteLength !== asset.byte_size) throw new Error('Byte size mismatch')
          setContent(new TextDecoder().decode(buffer))
          loadedRef.current = loadKey
        } else {
          const buffer = await response.arrayBuffer()
          if (cancelled || abort.signal.aborted) return
          if (buffer.byteLength !== asset.byte_size) throw new Error('Byte size mismatch')
          // Force the type for the native PDF viewer and use the narrow raster
          // allowlist for images; uploads often arrive as octet-stream.
          const type = kind === 'pdf'
            ? 'application/pdf'
            : (rasterImageMime(asset.mime_type, asset.filename) ?? 'application/octet-stream')
          const nextUrl = URL.createObjectURL(new Blob([buffer], { type }))
          if (blobRef.current) URL.revokeObjectURL(blobRef.current)
          blobRef.current = nextUrl
          setBlobUrl(nextUrl)
          loadedRef.current = loadKey
        }
      } catch {
        if (!cancelled && !abort.signal.aborted) {
          setError('This file could not be loaded.')
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()

    return () => {
      cancelled = true
      abort.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asset?.id, strategy, kind, organizationPublicId, projectPublicId])

  useEffect(() => () => {
    if (!blobRef.current) return
    URL.revokeObjectURL(blobRef.current)
    blobRef.current = null
    loadedRef.current = null
  }, [])

  return { content, blobUrl, loading, error }
}
