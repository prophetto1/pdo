import { Button } from '@/components/ui/button'
// Adapted from OpenAgents ArtifactPanel (Apache-2.0). See apps/web/third-party/openagents.
import type { ReactNode, Ref } from 'react'
import type { ResultEntry, WorkbenchResultEvent } from '@/lib/workbench-result-state'
import { ToolResultCard } from './ToolResultCard'

export function AdjacentWorkPane({ headingRef, header, selected, entries, pinned, following, children, onSelect, onOpen, onPin, onFollow, onClose, labelFor }: {
  headingRef: Ref<HTMLHeadingElement>
  header: string
  selected?: ResultEntry
  entries: ResultEntry[]
  pinned: boolean
  following: boolean
  children?: ReactNode
  labelFor: (id: string) => string | undefined
  onSelect: (event: WorkbenchResultEvent) => void
  onOpen: (event: WorkbenchResultEvent) => void
  onPin: () => void
  onFollow: () => void
  onClose: () => void
}) {
  return <section aria-label="Tool activity" data-testid="adjacent-tool-work" className="flex h-full min-h-0 min-w-0 flex-col">
    <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
      <h2 ref={headingRef} tabIndex={-1} className="min-w-0 flex-1 truncate text-sm font-semibold" title={selected?.event.resource?.path}>{selected?.event.resource?.path ?? header}</h2>
      {selected && <Button size="sm" type="button" variant={pinned ? 'outline' : 'ghost'} disabled={selected.conflict} aria-pressed={pinned} onClick={onPin}>Pin result</Button>}
      <Button size="sm" type="button" variant="ghost" onClick={onClose}>Close activity</Button>
    </header>
    <div className="grid content-start gap-3 overflow-y-auto px-3 py-3" tabIndex={0} aria-label="Results">
      {selected && <section aria-label="Selected result" className="grid gap-2">
        <ToolResultCard entry={selected} agentLabel={labelFor(selected.event.agentPublicId)} onOpen={() => onOpen(selected.event)} />
        <div className="flex flex-wrap gap-1">
          <Button size="sm" type="button" variant="outline" disabled={selected.conflict} aria-pressed={following} onClick={onFollow}>Follow this run</Button>
        </div>
      </section>}
      {children}
      {entries.length === 0 && <p className="text-sm text-muted-foreground">No file inspections in this chat.</p>}
      {entries.filter(entry => entry !== selected).map(entry => <ToolResultCard key={entry.event.toolCallId + entry.event.deliveryId} entry={entry}
        agentLabel={labelFor(entry.event.agentPublicId)} onSelect={() => onSelect(entry.event)} />)}
    </div>
  </section>
}
