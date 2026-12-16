import type { FileKind } from './file-types'

/* Adapted from OpenAgents workspace/frontend/components/files/preview-load.ts
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 uses only text/blob strategies through PDO's project-authorized content
 * GET; HTML/remote URL strategies are dropped and SVG is never rendered
 * inline. See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

/** Text we're willing to pull into the browser and lay out. Past this a
 * preview is slower and less useful than the download button. */
export const MAX_TEXT_BYTES = 2 * 1024 * 1024
/** Upper bound for a binary preview; matches the API's content byte cap. */
export const MAX_BINARY_PREVIEW_BYTES = 100 * 1024 * 1024

export type LoadStrategy = 'text' | 'blob' | 'none'

const RASTER_EXTENSION_MIME: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  webp: 'image/webp',
  bmp: 'image/bmp',
  ico: 'image/x-icon',
}

const RASTER_CONTENT_TYPES = new Set(Object.values(RASTER_EXTENSION_MIME))

/** Narrow raster allowlist; SVG and other image kinds stay download-only. */
export function rasterImageMime(contentType: string, filename: string): string | null {
  const base = (filename || '').split('/').pop() || filename || ''
  const idx = base.lastIndexOf('.')
  const extension = idx > 0 ? base.slice(idx + 1).toLowerCase() : ''
  if (extension) return RASTER_EXTENSION_MIME[extension] ?? null
  const ct = (contentType || '').split(';')[0].trim().toLowerCase()
  return RASTER_CONTENT_TYPES.has(ct) ? ct : null
}

function isDelimitedSheet(contentType: string, filename: string): boolean {
  const ct = (contentType || '').split(';')[0].trim().toLowerCase()
  return /\.(csv|tsv)$/i.test(filename) || ct === 'text/csv' || ct === 'text/tab-separated-values'
}

/** How the preview gets at an asset's bytes: text into state, PDFs/raster
 * images into a blob URL, everything else download-only. */
export function loadStrategyFor(kind: FileKind, contentType: string, filename: string): LoadStrategy {
  switch (kind) {
    case 'markdown':
    case 'text':
    case 'code':
      return 'text'
    case 'sheet':
      return isDelimitedSheet(contentType, filename) ? 'text' : 'none'
    case 'pdf':
      return 'blob'
    case 'image':
      return rasterImageMime(contentType, filename) ? 'blob' : 'none'
    default:
      return 'none'
  }
}
