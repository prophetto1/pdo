import { cn } from '@/lib/cn'
import { getFileTypeMeta } from './file-types'

/* Adapted from OpenAgents workspace/frontend/components/files/file-tiles.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

/** Row-sized icon for preview headers and lists. */
export function getFileIcon(contentType: string | undefined, filename: string, className?: string) {
  const { icon: Icon, color } = getFileTypeMeta(contentType, filename)
  return <Icon className={cn('size-4 shrink-0', className)} style={{ color }} />
}

/** Bare large icon — for preview placeholders, where the tile would be noise. */
export function getFileIconLarge(contentType: string | undefined, filename: string, className?: string) {
  const { icon: Icon, color } = getFileTypeMeta(contentType, filename)
  return <Icon className={cn('size-10 shrink-0', className)} style={{ color }} />
}
