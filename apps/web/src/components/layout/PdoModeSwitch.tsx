import { MessagesSquare, Monitor } from 'lucide-react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { WorkbenchMode } from '@/lib/workbench-view-state'

/** PDO Tabs substitute for the launcher control whose notice provenance is unresolved. */
export function PdoModeSwitch({ mode, onChange, compact }: {
  mode: WorkbenchMode
  onChange: (mode: WorkbenchMode) => void
  compact: boolean
}) {
  return (
    <Tabs value={mode} onValueChange={(value) => onChange(value as WorkbenchMode)} orientation={compact ? 'vertical' : 'horizontal'}>
      <TabsList aria-label="Navigation context" className="w-full">
        <TabsTrigger value="workspace" aria-label="Workspace" title="Workspace">
          {compact && <MessagesSquare aria-hidden="true" className="size-4" />}
          {!compact && <span>Workspace</span>}
        </TabsTrigger>
        <TabsTrigger value="computer" aria-label="Computer" title="Computer">
          {compact && <Monitor aria-hidden="true" className="size-4" />}
          {!compact && <span>Computer</span>}
        </TabsTrigger>
      </TabsList>
    </Tabs>
  )
}
