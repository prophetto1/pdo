'use client'

import { useEffect } from 'react'

import { WorkspaceSearchDialog } from '@/components/search/WorkspaceSearchDialog'
import { useWorkspaceSearch } from '@/hooks/use-workspace-search'

export function WorkspaceSearchHost() {
  const { close, isOpen, open } = useWorkspaceSearch()

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        if (isOpen) {
          close()
        } else {
          open()
        }
      }
    }

    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [close, isOpen, open])

  return <WorkspaceSearchDialog />
}
