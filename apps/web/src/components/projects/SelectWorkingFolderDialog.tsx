'use client'

import { type FormEvent, useEffect, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { IconFolderOpen, IconPlus } from '@tabler/icons-react'
import { Link } from 'react-router'

import { Button } from '@/components/ui/button'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { errorMessage, isLocalPdoRuntime } from '@/lib/pdo-api'
import { pickLocalWorkingFolder } from '@/lib/home-start-api'
import { notify } from '@/lib/notify'

export type SelectWorkingFolderDialogProps = {
  mode?: 'attach' | 'recover'
  onOpenChange: (open: boolean) => void
  onPathSelected: (path: string) => void
  open: boolean
  previousPath?: string | null
  projectFilesHref?: string | null
  projectName?: string
}

export function SelectWorkingFolderDialog(props: SelectWorkingFolderDialogProps) {
  if (isLocalPdoRuntime(window.location.href)) return <LocalWorkingFolderDialog {...props} />

  const { onOpenChange, open, projectFilesHref } = props
  const localPdoUrl = 'http://127.0.0.1:8800'
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg" data-testid="select-working-folder-dialog">
        <DialogHeader>
          <DialogTitle>{projectFilesHref ? 'Project working folder' : 'New project'}</DialogTitle>
          <DialogDescription>
            {projectFilesHref
              ? 'This project’s working folder is on a local device. The hosted PDO cannot read it. Open PDO on that device to use the folder.'
              : 'Creating a project with a folder on this computer requires the local PDO app. The hosted PDO cannot read folders on your computer.'}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter className="flex-col gap-2 sm:flex-row sm:justify-end">
          <Button onClick={() => onOpenChange(false)} type="button" variant="outline">Close</Button>
          <Button asChild>
            <a href={localPdoUrl} rel="noreferrer" target="_blank">Open local PDO</a>
          </Button>
          {projectFilesHref && (
            <Button asChild variant="outline">
              <Link to={projectFilesHref}>Open cloud Project Files</Link>
            </Button>
          )}
        </DialogFooter>
        {projectFilesHref && (
          <p className="text-[10px] leading-relaxed text-muted-foreground">
            Cloud Project Files are uploaded assets in PDO; they are not the working folder on your computer.
          </p>
        )}
      </DialogContent>
    </Dialog>
  )
}

function LocalWorkingFolderDialog({
  mode = 'attach',
  onOpenChange,
  onPathSelected,
  open,
  previousPath,
  projectName,
}: SelectWorkingFolderDialogProps) {
  const operatorAccess = usePlatformOperatorAccess()
  const [pathDraft, setPathDraft] = useState('')
  const [pathOpen, setPathOpen] = useState(false)

  useEffect(() => {
    if (!open) {
      setPathDraft('')
      setPathOpen(false)
    }
  }, [open])

  const checkingAccess = operatorAccess.isPending || operatorAccess.fetchStatus !== 'idle'
  const hasOperatorAccess = operatorAccess.isSuccess && !checkingAccess && operatorAccess.data?.allowed === true

  const browseFolder = useMutation({
    mutationFn: pickLocalWorkingFolder,
    onSuccess: (result) => {
      if (result.cancelled || !result.path?.trim()) {
        notify.message('Folder selection canceled.')
        return
      }
      commitPath(result.path.trim())
    },
  })

  const operatorDenied = operatorAccess.isSuccess && !checkingAccess && !hasOperatorAccess
  const operatorError = operatorAccess.error
  const busy = browseFolder.isPending
  const folderActionsDisabled = busy || !hasOperatorAccess
  const recovering = mode === 'recover'

  function commitPath(path: string) {
    const trimmed = path.trim()
    if (!open || !hasOperatorAccess || !trimmed) return
    onPathSelected(trimmed)
    onOpenChange(false)
  }

  function handlePathSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (folderActionsDisabled) return
    commitPath(pathDraft)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="gap-0 overflow-hidden p-0 sm:max-w-lg"
        data-testid="select-working-folder-dialog"
      >
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle className="text-sm">
            {recovering ? 'Locate existing project folder' : 'Select project folder'}
          </DialogTitle>
          <DialogDescription className="text-xs">
            {recovering ? (
              <>
                Choose the current location of {projectName?.trim() || 'this project'}. PDO will
                reconnect only when the folder&apos;s existing .pdo identity matches this project.
              </>
            ) : (
              <>
                Pick a project folder on this computer. Git is optional. PDO checks its
                project-local .pdo identity before anything changes.
              </>
            )}
          </DialogDescription>
        </DialogHeader>

        {recovering && previousPath?.trim() ? (
          <div className="border-b border-border/60 bg-muted/30 px-5 py-3">
            <p className="text-[10px] font-medium uppercase tracking-[0.08em] text-muted-foreground">
              Previously attached
            </p>
            <p className="mt-1 truncate font-mono text-xs text-foreground" title={previousPath}>
              {previousPath}
            </p>
          </div>
        ) : null}

        <div className="p-4">
          <Button
            aria-label={
              recovering ? 'Locate existing project folder' : 'Browse for project folder'
            }
            className="h-9 w-full justify-center gap-2 active:scale-95"
            disabled={folderActionsDisabled}
            onClick={() => browseFolder.mutate()}
            type="button"
          >
            {browseFolder.isPending ? (
              <Spinner className="size-4" />
            ) : (
              <IconFolderOpen className="size-4" />
            )}
            {recovering ? 'Locate folder…' : 'Browse folder…'}
          </Button>
        </div>

        <div className="border-t border-border/60 p-4">
          <Collapsible onOpenChange={setPathOpen} open={pathOpen}>
            <CollapsibleTrigger asChild>
              <Button
                className="h-8 px-0 text-xs"
                disabled={folderActionsDisabled}
                type="button"
                variant="link"
              >
                {pathOpen ? 'Hide path entry' : 'Or paste a folder path'}
              </Button>
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-2">
              <form className="grid gap-2" onSubmit={handlePathSubmit}>
                <Field>
                  <FieldLabel htmlFor="pdo-select-working-folder-path">
                    Absolute folder path
                  </FieldLabel>
                  <div className="flex gap-2">
                    <Input
                      autoComplete="off"
                      className="h-9 min-w-0 font-mono text-xs"
                      disabled={folderActionsDisabled}
                      id="pdo-select-working-folder-path"
                      onChange={(event) => setPathDraft(event.currentTarget.value)}
                      placeholder="C:\Work\my-project"
                      value={pathDraft}
                    />
                    <Button
                      aria-label="Use pasted folder path"
                      className="h-9 shrink-0 active:scale-95"
                      disabled={!pathDraft.trim() || folderActionsDisabled}
                      size="sm"
                      type="submit"
                    >
                      <IconPlus className="size-4" />
                      Use path
                    </Button>
                  </div>
                </Field>
                <p className="text-[10px] leading-relaxed text-muted-foreground">
                  Existing project folder on this computer. Does not need to be a Git repository yet.
                </p>
              </form>
            </CollapsibleContent>
          </Collapsible>
        </div>

        {checkingAccess ? (
          <p aria-live="polite" className="border-t px-4 py-2 text-xs text-muted-foreground">
            Checking local runtime access…
          </p>
        ) : null}

        {operatorDenied ? (
          <p
            aria-live="polite"
            className="border-t border-destructive/30 bg-destructive/5 px-4 py-2 text-xs text-destructive"
          >
            The local runtime is required to select a local project folder.
          </p>
        ) : null}

        {operatorError ? (
          <p
            aria-live="polite"
            className="border-t border-destructive/30 bg-destructive/5 px-4 py-2 text-xs text-destructive"
          >
            {errorMessage(operatorError)}
          </p>
        ) : null}

        <DialogFooter className="border-t border-border px-5 py-3 sm:justify-end">
          <Button
            className="active:scale-95"
            disabled={busy}
            onClick={() => onOpenChange(false)}
            type="button"
            variant="outline"
          >
            Cancel
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
