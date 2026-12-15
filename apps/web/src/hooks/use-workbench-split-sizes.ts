import { useEffect, useMemo, useState, type RefObject } from 'react'

import {
  workbenchSplitSizesFromGroupWidth,
  type WorkbenchSplitSizes,
} from '@/lib/workbench-shell-layout'

/**
 * Live split-group width → panel min/max sizes from the shell layout contract.
 * Pass a ref to the ResizablePanelGroup (or its wrapper) so dock max tracks viewport.
 */
export function useWorkbenchSplitSizes(
  groupRef: RefObject<HTMLElement | null>
): WorkbenchSplitSizes {
  const [groupWidthPx, setGroupWidthPx] = useState(0)

  useEffect(() => {
    const element = groupRef.current
    if (!element) {
      return
    }

    const observer = new ResizeObserver(([entry]) => {
      setGroupWidthPx(entry.contentRect.width)
    })

    observer.observe(element)
    setGroupWidthPx(element.getBoundingClientRect().width)

    return () => observer.disconnect()
  }, [groupRef])

  return useMemo(
    () => workbenchSplitSizesFromGroupWidth(groupWidthPx),
    [groupWidthPx]
  )
}
