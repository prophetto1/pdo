// Adapted from packages/launcher/src/renderer/pages/install/components/marketplace-table.tsx (MIT package).
import { Button } from '@/components/ui/button'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import type { SetupPreset } from '@/lib/agent-capabilities-api'

import { AgentIcon } from './agent-icon'
import { describeEntry, runtimeOf, titleOf } from './entry-meta'
import { AgentActionButton, AgentStatusBadge, MarketplaceTags, type MarketplaceActions } from './marketplace-grid'

export function MarketplaceTable({ rows, onOpen, onAdd, readOnly }: { rows: SetupPreset[] } & MarketplaceActions) {
  return <div className="min-w-0 overflow-hidden rounded-xl border">
    <Table aria-label="Agent Marketplace results">
      <TableHeader><TableRow>
        <TableHead>Agent</TableHead>
        <TableHead>Status</TableHead>
        <TableHead>Runtime</TableHead>
        <TableHead className="text-right">Actions</TableHead>
      </TableRow></TableHeader>
      <TableBody>{rows.map(entry => (
        <TableRow key={entry.id}>
          <TableCell className="min-w-48 whitespace-normal">
            <div className="flex items-start gap-2.5">
              <AgentIcon icon={entry.marketplace?.icon} size={32} />
              <div className="grid gap-1">
                <Button className="h-auto w-fit max-w-full justify-start px-0 py-0 text-left whitespace-normal"
                  type="button" variant="link" onClick={() => onOpen(entry)}>{titleOf(entry)}</Button>
                <span className="line-clamp-2 text-xs text-muted-foreground">{describeEntry(entry)}</span>
                <MarketplaceTags entry={entry} />
              </div>
            </div>
          </TableCell>
          <TableCell><AgentStatusBadge entry={entry} /></TableCell>
          <TableCell className="font-mono text-xs">{runtimeOf(entry)}</TableCell>
          <TableCell><div className="flex justify-end"><AgentActionButton entry={entry} onOpen={onOpen} onAdd={onAdd} readOnly={readOnly} /></div></TableCell>
        </TableRow>
      ))}</TableBody>
    </Table>
  </div>
}
