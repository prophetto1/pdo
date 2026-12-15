import { getIcon } from 'material-file-icons'

import { cn } from '@/lib/cn'

export type FileTypeIconProps = {
  /** File name or full path; only the basename drives icon selection. */
  path: string
  className?: string
  /**
   * Fixed square size in CSS pixels. The material icon set renders as square
   * SVGs, so one dimension controls both.
   */
  size?: number
}

function basename(path: string): string {
  const trimmed = path.replace(/\\/g, '/')
  const segments = trimmed.split('/')
  return segments[segments.length - 1] ?? path
}

/**
 * File-type icon from the material-file-icons set (MIT; sourced from
 * PKief/vscode-material-icon-theme). Renders the icon's own SVG markup,
 * which carries its intrinsic brand colors; sizing/positioning stay in the
 * caller's class.
 */
export function FileTypeIcon({ path, className, size = 16 }: FileTypeIconProps) {
  const icon = getIcon(basename(path))
  return (
    <span
      aria-hidden
      className={cn('inline-flex shrink-0 items-center justify-center', className)}
      dangerouslySetInnerHTML={{ __html: icon.svg }}
      style={{ width: size, height: size, fontSize: 0, lineHeight: 0 }}
    />
  )
}
