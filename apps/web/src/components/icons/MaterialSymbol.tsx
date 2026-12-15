import type { HTMLAttributes } from 'react'

import { MATERIAL_SYMBOL_SVG_OUTLINED } from '@/components/icons/material-symbol-svgs'
import { cn } from '@/lib/cn'

/**
 * Google Material Symbols as **inline SVG** (vector paths).
 * Source: `@material-symbols/svg-100` outlined weight 100 — not a web font.
 * Catalog: https://fonts.google.com/icons
 *
 * Pixel box (square — never non-uniform scale):
 * - sm  18
 * - md  20  default
 * - lg  20
 * - xl  24
 */
export type MaterialSymbolSize = 'sm' | 'md' | 'lg' | 'xl'

const PIXEL_BOX: Record<MaterialSymbolSize, number> = {
  sm: 18,
  md: 20,
  lg: 20,
  xl: 24,
}

export type MaterialSymbolProps = {
  name: string
  size?: MaterialSymbolSize
  fill?: boolean
  className?: string
  title?: string
} & Omit<HTMLAttributes<HTMLSpanElement>, 'children'>

/**
 * Normalize package SVG into a square, non-stretched icon at `px`.
 * Package files ship as 48×48 with viewBox "0 -960 960 960".
 */
function prepareSvgMarkup(raw: string, px: number): string {
  let svg = raw.trim()
  // Force square box + aspect lock (circles stay circular)
  if (/\swidth="[^"]*"/.test(svg)) {
    svg = svg.replace(/\swidth="[^"]*"/, ` width="${px}"`)
  } else {
    svg = svg.replace('<svg', `<svg width="${px}"`)
  }
  if (/\sheight="[^"]*"/.test(svg)) {
    svg = svg.replace(/\sheight="[^"]*"/, ` height="${px}"`)
  } else {
    svg = svg.replace('<svg', `<svg height="${px}"`)
  }
  if (!/\spreserveAspectRatio=/.test(svg)) {
    svg = svg.replace('<svg', '<svg preserveAspectRatio="xMidYMid meet"')
  }
  // currentColor so theme text color applies; do not stretch via CSS
  svg = svg.replace(
    '<svg',
    '<svg fill="currentColor" focusable="false" aria-hidden="true" style="display:block;width:100%;height:100%;max-width:none;max-height:none"',
  )
  return svg
}

export function MaterialSymbol({
  name,
  size = 'md',
  fill: _fill = false,
  className,
  title,
  style,
  ...rest
}: MaterialSymbolProps) {
  const px = PIXEL_BOX[size]
  const raw = MATERIAL_SYMBOL_SVG_OUTLINED[name]
  if (!raw) {
    if (import.meta.env.DEV) {
      console.warn(`[MaterialSymbol] missing SVG for "${name}" — add to material-symbol-svgs.ts`)
    }
    return null
  }

  return (
    <span
      aria-hidden={title ? undefined : true}
      className={cn('material-symbol-svg', className)}
      data-size={size}
      data-symbol={name}
      role={title ? 'img' : undefined}
      style={{
        width: px,
        height: px,
        minWidth: px,
        minHeight: px,
        maxWidth: px,
        maxHeight: px,
        ...style,
      }}
      title={title}
      {...rest}
      dangerouslySetInnerHTML={{ __html: prepareSvgMarkup(raw, px) }}
    />
  )
}
