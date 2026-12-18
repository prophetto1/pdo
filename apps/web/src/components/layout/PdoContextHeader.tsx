/** Adapted AppHeader title/action composition, OpenAgents Apache-2.0.
 * Explicit props replace donor global stores, portals and onboarding inference. */
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import type { WorkDestination } from '@/lib/workbench-view-state'
import { Wrench } from 'lucide-react'

export function ThreadToolsMenu({ onTool, compact = false }: {
  onTool: (tool: WorkDestination) => void
  compact?: boolean
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button aria-label="Thread tools" title="Thread tools" size={compact ? 'icon-sm' : 'sm'} variant={compact ? 'ghost' : 'outline'}>
          {compact ? <Wrench aria-hidden="true" /> : 'Thread tools'}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onClick={() => onTool('agents')}>Participants</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
