'use client'

import { type FormEvent, useEffect, useState } from 'react'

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

export type ProjectCreateInput = {
  description: string
  goals: string
  name: string
}

type CreateProjectDialogProps = {
  isSubmitting?: boolean
  onCreate: (input: ProjectCreateInput) => Promise<void> | void
  onOpenChange: (open: boolean) => void
  open: boolean
}

const EMPTY_FORM: ProjectCreateInput = {
  description: '',
  goals: '',
  name: '',
}

export function CreateProjectDialog({
  isSubmitting = false,
  onCreate,
  onOpenChange,
  open,
}: CreateProjectDialogProps) {
  const [error, setError] = useState<string | null>(null)
  const [form, setForm] = useState<ProjectCreateInput>(EMPTY_FORM)

  useEffect(() => {
    if (!open) {
      setError(null)
      setForm(EMPTY_FORM)
    }
  }, [open])

  async function submitProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()

    const name = form.name.trim()

    if (!name) {
      setError('Enter a project name.')
      return
    }

    try {
      await onCreate({
        description: form.description.trim(),
        goals: form.goals.trim(),
        name,
      })
    } catch {
      // The parent mutation owns the user-facing failure notification.
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="gap-0 overflow-hidden p-0 sm:max-w-xl">
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle className="text-sm">New project</DialogTitle>
          <DialogDescription className="text-xs">
            Create a workspace project to group agents, sessions, files, and goals.
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-5 p-5" onSubmit={submitProject}>
          <div className="grid gap-3">
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium text-foreground">Project</span>
              <Input
                autoFocus
                aria-label="Project name"
                onChange={(event) => {
                  setError(null)
                  setForm((value) => ({ ...value, name: event.target.value }))
                }}
                placeholder="platform-operations"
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
                placeholder="Workspace for coordinating runtime agents and product surfaces."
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
                placeholder="Ship scoped workbench sessions"
                value={form.goals}
              />
            </label>
          </div>

          {error ? (
            <div className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </div>
          ) : null}

          <DialogFooter>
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
              {isSubmitting ? 'Creating...' : 'Create'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
