'use client'

import { type FormEvent, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { isLocalPdoRuntime } from '@/lib/pdo-api'
import type { CloudProjectCreateInput } from '@/lib/projects-client'

type CreateProjectDialogProps = {
  isSubmitting?: boolean
  onCreate: (input: CloudProjectCreateInput) => Promise<void> | void
  onOpenChange: (open: boolean) => void
  onUseWorkingFolder: () => void
  open: boolean
}

const EMPTY_FORM: CloudProjectCreateInput = {
  description: '',
  goals: '',
  name: '',
}

export function CreateProjectDialog({
  isSubmitting = false,
  onCreate,
  onOpenChange,
  onUseWorkingFolder,
  open,
}: CreateProjectDialogProps) {
  const [error, setError] = useState<string | null>(null)
  const [form, setForm] = useState<CloudProjectCreateInput>(EMPTY_FORM)
  const submitting = useRef(false)
  const localBrowser = isLocalPdoRuntime(window.location.href)
  const folderAccess = usePlatformOperatorAccess(open && localBrowser)
  const canUseFolder = localBrowser && folderAccess.isSuccess
    && folderAccess.fetchStatus === 'idle' && folderAccess.data?.allowed === true

  useEffect(() => {
    if (!open) {
      setError(null)
      setForm(EMPTY_FORM)
    }
  }, [open])

  async function submitProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()

    if (submitting.current || isSubmitting) return
    const name = form.name.trim()

    if (!name) {
      setError('Enter a project name.')
      return
    }

    submitting.current = true
    setError(null)
    try {
      await onCreate({
        description: form.description.trim(),
        goals: form.goals.trim(),
        name,
      })
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not create the project.')
    } finally {
      submitting.current = false
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!submitting.current && !isSubmitting) onOpenChange(next) }}>
      <DialogContent className="gap-0 overflow-hidden p-0 sm:max-w-xl">
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle className="text-sm">New project</DialogTitle>
          <DialogDescription className="text-xs">
            Create a project in the cloud for this organization.
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-5 p-5" onSubmit={submitProject}>
          <div className="grid gap-3">
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium text-foreground">Project name</span>
              <Input
                autoFocus
                aria-label="Project name"
                onChange={(event) => {
                  setError(null)
                  setForm((value) => ({ ...value, name: event.target.value }))
                }}
                maxLength={160}
                required
                value={form.name}
              />
            </label>
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium text-foreground">Description</span>
              <Textarea
                aria-label="Project description"
                className="min-h-24 resize-none"
                onChange={(event) =>
                  setForm((value) => ({ ...value, description: event.target.value }))
                }
                maxLength={4000}
                value={form.description}
              />
            </label>
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium text-foreground">Goals</span>
              <Input
                aria-label="Project goals"
                onChange={(event) =>
                  setForm((value) => ({ ...value, goals: event.target.value }))
                }
                maxLength={4000}
                value={form.goals}
              />
            </label>
          </div>

          {error ? (
            <div role="alert" className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </div>
          ) : null}

          <DialogFooter>
            {canUseFolder ? <Button className="sm:mr-auto" onClick={onUseWorkingFolder} disabled={isSubmitting} type="button" variant="ghost">
              Use a working folder
            </Button> : null}
            <Button
              className="active:scale-95"
              disabled={isSubmitting}
              onClick={() => onOpenChange(false)}
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
            <Button className="active:scale-95" disabled={isSubmitting} type="submit">
              {isSubmitting ? 'Creating…' : 'Create project'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
