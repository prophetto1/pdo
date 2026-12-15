import { useEffect, useState } from 'react'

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

export type WorkspaceDocumentDialogRequest = {
  kind: 'close' | 'transition'
  paths: string[]
}

export function WorkspaceDocumentDialogs({
  onCancel,
  onDiscard,
  onSave,
  request,
}: {
  onCancel: () => void
  onDiscard: () => void
  onSave: () => Promise<{ failingPath?: string; ok: boolean }>
  request: WorkspaceDocumentDialogRequest | null
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const saveAll = request?.kind === 'transition'

  useEffect(() => {
    setBusy(false)
    setError(null)
  }, [request])

  const handleSave = async () => {
    if (!request || busy) return
    setBusy(true)
    setError(null)
    try {
      const result = await onSave()
      if (!result.ok) {
        setError(result.failingPath
          ? `Could not finish saving ${result.failingPath}. The transition remains blocked.`
          : 'Could not finish saving. The transition remains blocked.')
      }
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : 'Could not finish saving.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <AlertDialog
      onOpenChange={(open) => {
        if (!open && request && !busy) onCancel()
      }}
      open={Boolean(request)}
    >
      <AlertDialogContent data-testid="workspace-document-dialog">
        <AlertDialogHeader>
          <AlertDialogTitle>
            {saveAll ? 'Save workspace files before leaving?' : 'Save this file before closing?'}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {saveAll
              ? 'The following files have unsaved changes.'
              : 'This file has unsaved changes.'}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="max-h-32 space-y-1 overflow-auto rounded-md border border-border bg-muted/30 px-2 py-1.5 font-mono text-[11px] text-foreground">
          {(request?.paths ?? []).map((path) => <li className="truncate" key={path}>{path}</li>)}
        </ul>
        {error ? <p className="text-sm text-destructive" role="alert">{error}</p> : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>
            Cancel
          </AlertDialogCancel>
          <AlertDialogAction
            disabled={busy}
            onClick={(event) => {
              event.preventDefault()
              onDiscard()
            }}
            variant="secondary"
          >
            {saveAll ? "Don't Save All" : "Don't Save"}
          </AlertDialogAction>
          <AlertDialogAction
            disabled={busy}
            onClick={(event) => {
              event.preventDefault()
              void handleSave()
            }}
          >
            {busy ? 'Saving...' : saveAll ? 'Save All' : 'Save'}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

export function WorkspaceConfirmDialog({
  confirmLabel,
  description,
  onCancel,
  onConfirm,
  open,
  title,
}: {
  confirmLabel: string
  description: string
  onCancel: () => void
  onConfirm: () => void
  open: boolean
  title: string
}) {
  return (
    <AlertDialog onOpenChange={(nextOpen) => { if (!nextOpen) onCancel() }} open={open}>
      <AlertDialogContent size="sm">
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={(event) => {
              event.preventDefault()
              onConfirm()
            }}
            variant="destructive"
          >
            {confirmLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
