import { useState } from 'react'

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import type { ClientSessionScope } from '@/lib/session-scope'
import {
  cleanupProjectWorkspaceRecovery,
  getProjectWorkspaceRecovery,
  keepCurrentProjectWorkspaceRecovery,
  restoreProjectWorkspaceRecovery,
  type WorkspaceMutationCapabilities,
  type WorkspaceMutationResult,
  type WorkspaceRecoveryItem,
} from '@/lib/workspace-api'

function shortRevision(revision?: string | null) {
  return revision ? revision.slice(0, 12) : 'Unavailable'
}

export function WorkspaceRecoveryPanel({
  capabilities,
  onResolved,
  scope,
}: {
  capabilities: WorkspaceMutationCapabilities
  onResolved: (result: WorkspaceMutationResult) => Promise<void>
  scope: ClientSessionScope
}) {
  const [selected, setSelected] = useState<WorkspaceRecoveryItem | null>(null)
  const [inspection, setInspection] = useState<WorkspaceMutationResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const items = capabilities.mutation.recovery_items ?? []
  const mutationAuthority = {
    repository_attachment_public_id: capabilities.repository_attachment_public_id,
    repository_public_id: capabilities.repository_public_id,
  }

  if (!items.length) return null

  const assertAuthority = (result: WorkspaceMutationResult) => {
    if (
      result.repository_public_id !== capabilities.repository_public_id
      || result.repository_attachment_public_id
        !== capabilities.repository_attachment_public_id
    ) throw new Error('The recovery response did not match the active repository attachment.')
  }

  const inspect = async (item: WorkspaceRecoveryItem) => {
    setSelected(item)
    setInspection(null)
    setError(null)
    setBusy(true)
    try {
      const result = await getProjectWorkspaceRecovery(scope, item.recovery_id)
      assertAuthority(result)
      setInspection(result)
    } catch (inspectError) {
      setError(inspectError instanceof Error ? inspectError.message : 'Recovery inspection failed.')
    } finally {
      setBusy(false)
    }
  }

  const act = async (action: 'cleanup' | 'keep' | 'restore') => {
    if (!selected || busy) return
    const reviewedCurrentRevision = inspection?.current?.revision
    if (
      (action === 'keep' || (action === 'cleanup' && selected.kind === 'save_transaction'))
      && (!reviewedCurrentRevision || reviewedCurrentRevision !== selected.current_revision)
    ) return
    setBusy(true)
    setError(null)
    try {
      let result: WorkspaceMutationResult
      if (action === 'restore') {
        result = await restoreProjectWorkspaceRecovery(
          scope,
          selected.recovery_id,
          mutationAuthority,
        )
      } else if (action === 'keep' && reviewedCurrentRevision) {
        result = await keepCurrentProjectWorkspaceRecovery(
          scope,
          selected.recovery_id,
          reviewedCurrentRevision,
          mutationAuthority,
        )
      } else {
        result = await cleanupProjectWorkspaceRecovery(
          scope,
          selected.recovery_id,
          selected.kind === 'save_transaction' ? reviewedCurrentRevision : undefined,
          mutationAuthority,
        )
      }
      assertAuthority(result)
      await onResolved(result)
      setSelected(null)
      setInspection(null)
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : 'Recovery action failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      className="shrink-0 border-b border-amber-500/30 bg-amber-500/10 px-2 py-2 text-[11px]"
      data-testid="workspace-recovery-panel"
    >
      <p className="font-medium text-foreground">Workspace writes are quarantined</p>
      <p className="mt-0.5 text-muted-foreground">
        Review {items.length === 1 ? 'the recovery item' : `${items.length} recovery items`} before editing.
      </p>
      <div className="mt-1.5 space-y-1">
        {items.map((item) => (
          <button
            className="flex w-full min-w-0 items-center gap-2 rounded-sm border border-border/70 bg-background/70 px-1.5 py-1 text-left hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            key={`${item.kind}:${item.recovery_id}`}
            onClick={() => void inspect(item)}
            type="button"
          >
            <span className="min-w-0 flex-1 truncate font-mono">{item.path}</span>
            <span className="shrink-0 text-amber-600 dark:text-amber-400">Review</span>
          </button>
        ))}
      </div>

      <AlertDialog
        onOpenChange={(open) => {
          if (!open && !busy) {
            setSelected(null)
            setInspection(null)
            setError(null)
          }
        }}
        open={Boolean(selected)}
      >
        <AlertDialogContent data-testid="workspace-recovery-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>Review workspace recovery</AlertDialogTitle>
            <AlertDialogDescription>
              Ordinary writes remain disabled until this protected transaction is resolved.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-muted-foreground">Path</dt>
            <dd className="min-w-0 truncate font-mono">{selected?.path}</dd>
            <dt className="text-muted-foreground">State</dt>
            <dd>{selected?.state.replace(/_/g, ' ')}</dd>
            <dt className="text-muted-foreground">Current</dt>
            <dd className="font-mono">{shortRevision(selected?.current_revision)}</dd>
            {selected?.kind === 'save_transaction' ? (
              <>
                <dt className="text-muted-foreground">Original</dt>
                <dd className="font-mono">{shortRevision(selected.original_revision)}</dd>
                <dt className="text-muted-foreground">Intended</dt>
                <dd className="font-mono">{shortRevision(selected.intended_revision)}</dd>
              </>
            ) : null}
          </dl>
          {inspection?.current?.content !== undefined ? (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded-md border border-border bg-muted/30 p-2 text-[11px]">
              {inspection.current.content}
            </pre>
          ) : null}
          {busy && !inspection ? <p className="text-xs text-muted-foreground">Inspecting...</p> : null}
          {error ? <p className="text-xs text-destructive" role="alert">{error}</p> : null}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>
              Cancel
            </AlertDialogCancel>
            {selected?.kind === 'save_transaction' && selected.state === 'recovery_required' ? (
              <>
                <AlertDialogAction
                  disabled={
                    busy
                    || !inspection?.current?.revision
                    || inspection.current.revision !== selected.current_revision
                  }
                  onClick={(event) => {
                    event.preventDefault()
                    void act('keep')
                  }}
                  variant="secondary"
                >
                  Keep Current
                </AlertDialogAction>
                <AlertDialogAction
                  disabled={busy}
                  onClick={(event) => {
                    event.preventDefault()
                    void act('restore')
                  }}
                >
                  Restore Original
                </AlertDialogAction>
              </>
            ) : (
              <AlertDialogAction
                disabled={busy || (
                  selected?.kind === 'save_transaction'
                  && (
                    !inspection?.current?.revision
                    || inspection.current.revision !== selected.current_revision
                  )
                )}
                onClick={(event) => {
                  event.preventDefault()
                  void act('cleanup')
                }}
              >
                Clean Transaction
              </AlertDialogAction>
            )}
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
