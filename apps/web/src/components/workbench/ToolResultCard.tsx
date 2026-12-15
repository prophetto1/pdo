import { Button } from '@/components/ui/button'
// Adapted from OpenAgents MessageArtifacts (Apache-2.0). See apps/web/third-party/openagents.
import { IconFileText, IconLayoutSidebarRight } from '@tabler/icons-react'
import type { ResultEntry, WorkbenchResultEvent } from '@/lib/workbench-result-state'

const statusText: Record<WorkbenchResultEvent['status'], string> = {
  queued: 'Queued', starting: 'Starting', running: 'Reading', completed: 'Read complete', failed: 'Failed', cancelled: 'Cancelled',
}

export function ToolResultCard({ entry, onSelect, onOpen, agentLabel }: {
  entry: ResultEntry
  agentLabel?: string
  onSelect?: () => void
  onOpen?: () => void
}) {
  const { event, conflict } = entry
  return <article aria-label="File inspection result" data-status={event.status} data-testid="tool-result-card"
    data-call-id={event.toolCallId} className="grid min-w-0 gap-1.5 rounded-lg border border-border bg-card px-3 py-2 text-sm">
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <IconFileText aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 break-all font-medium">{event.resource?.path ?? 'File inspection'}</span>
      <span className="text-xs text-muted-foreground">{conflict ? 'Conflicting result' : statusText[event.status]}</span>
    </div>
    <p className="break-words text-xs text-muted-foreground">
      {agentLabel ?? event.agentPublicId} · Message {event.sourceMessageSequence}
      {event.resource && <> · {event.resource.size} bytes · <code title={event.resource.revision}>{event.resource.revision.slice(0, 12)}</code></>}
    </p>
    {conflict ? <p role="alert">Result history disagrees. Reconnect to check it again.</p> : event.error && <p>{event.error.message}</p>}
    <details className="min-w-0 text-xs text-muted-foreground">
      <summary className="cursor-pointer">Inspection details</summary>
      <dl className="mt-1 grid gap-1 break-all">
        {[['Agent', event.agentPublicId], ['Runtime', event.runtimeSessionId], ['Run', event.runId], ['Tool call', event.toolCallId],
          ['Request', event.inspectionRequestId], ['Source message', event.sourceMessageUid], ['Recorded', event.occurredAt],
          ...(event.resource ? [['Repository', event.resource.repositoryPublicId], ['Attachment', event.resource.repositoryAttachmentPublicId], ['Revision', event.resource.revision]] : [])].map(([label,value]) =>
          <div key={label}><dt className="inline font-medium">{label} </dt><dd className="inline font-mono">{value}</dd></div>)}
      </dl>
    </details>
    {!conflict && (onSelect || onOpen && event.resource) && <div className="flex flex-wrap gap-2">
      {onSelect && <Button type="button" size="sm" variant="ghost" onClick={onSelect}><IconLayoutSidebarRight aria-hidden className="size-3.5" />View result</Button>}
      {onOpen && event.resource && <Button type="button" size="sm" variant="outline" onClick={onOpen}>Open file</Button>}
    </div>}
  </article>
}
