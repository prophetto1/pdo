'use client'

import { type FormEvent, useEffect, useState } from 'react'
import { CircleAlert, FolderCheck } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import type {
  ProjectFolderExecutableOperation,
  ProjectFolderPlan,
} from '@/lib/projects-client'

export type NewProjectReviewInput = {
  localPath: string
  name: string
}

type NewProjectReviewDialogProps = {
  formError?: string | null
  isResolving?: boolean
  isSubmitting?: boolean
  localPath: string | null
  onCreate: (input: NewProjectReviewInput) => Promise<void> | void
  onOpenChange: (open: boolean) => void
  open: boolean
  plan: ProjectFolderPlan | null
  suggestedName: string
}

type OperationCopy = {
  alertTitle: string
  badge: string
  description: string
  primary: string
  submitting: string
  title: string
}

const OPERATION_COPY: Record<ProjectFolderExecutableOperation, OperationCopy> = {
  create: {
    alertTitle: 'New project folder',
    badge: 'Create',
    description: 'Confirm the name and local folder for this new project.',
    primary: 'Create project',
    submitting: 'Creating…',
    title: 'Create project',
  },
  open: {
    alertTitle: 'Existing identity confirmed',
    badge: 'Open',
    description: 'This folder is already attached to an existing PDO project.',
    primary: 'Open project',
    submitting: 'Opening…',
    title: 'Open existing project',
  },
  reconnect: {
    alertTitle: 'Repository continuity will be preserved',
    badge: 'Reconnect',
    description: 'Review the unavailable previous path and the selected replacement path.',
    primary: 'Reconnect and open',
    submitting: 'Reconnecting…',
    title: 'Reconnect existing project',
  },
  initialize: {
    alertTitle: 'PDO initialization required',
    badge: 'Initialize',
    description: 'This existing project folder needs its PDO control plane initialized.',
    primary: 'Initialize and open',
    submitting: 'Initializing…',
    title: 'Initialize project folder',
  },
  repair: {
    alertTitle: 'Derived PDO state will be repaired',
    badge: 'Repair',
    description: 'Only repairable derived state will be rebuilt for this existing project.',
    primary: 'Repair and open',
    submitting: 'Repairing…',
    title: 'Repair project folder',
  },
  adopt: {
    alertTitle: 'Empty scaffold will be adopted',
    badge: 'Adopt',
    description: 'No durable project state was found in this orphaned PDO scaffold.',
    primary: 'Adopt and open',
    submitting: 'Adopting…',
    title: 'Adopt empty PDO scaffold',
  },
}

export function NewProjectReviewDialog({
  formError = null,
  isResolving = false,
  isSubmitting = false,
  localPath,
  onCreate,
  onOpenChange,
  open,
  plan,
  suggestedName,
}: NewProjectReviewDialogProps) {
  const [nameError, setNameError] = useState<string | null>(null)
  const [name, setName] = useState(suggestedName)

  const operation = plan?.operation ?? null
  const executableOperation = operation && operation !== 'blocked' ? operation : null
  const operationCopy = executableOperation ? OPERATION_COPY[executableOperation] : null
  const editableName = executableOperation === 'create' || executableOperation === 'adopt'
  const blocked = plan?.operation === 'blocked'

  useEffect(() => {
    if (!open) {
      setNameError(null)
      return
    }
    setName(plan?.project?.name ?? suggestedName)
    setNameError(null)
  }, [open, plan?.plan_token, plan?.project?.name, suggestedName])

  async function submitProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!plan?.allowed || !executableOperation) return

    const trimmedName = name.trim()
    const path = localPath?.trim() ?? ''
    if (!trimmedName) {
      setNameError('Enter a project name.')
      return
    }
    if (!path) return

    try {
      await onCreate({ localPath: path, name: trimmedName })
    } catch {
      // The parent mutation owns command errors and keeps this reviewed plan visible.
    }
  }

  const title = isResolving
    ? 'Checking project folder'
    : blocked
      ? 'Folder cannot be used'
      : operationCopy?.title ?? 'Project folder unavailable'
  const description = isResolving
    ? 'PDO is reading folder identity and repository ownership without changing either.'
    : blocked
      ? 'PDO blocked this operation before making any project or folder changes.'
      : operationCopy?.description ?? 'The selected folder could not be classified.'

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-h-[calc(100dvh-2rem)] gap-0 overflow-y-auto p-0 sm:max-w-lg"
        showCloseButton={!isSubmitting}
      >
        <DialogHeader className="border-b border-border px-5 py-4 pr-12">
          <DialogTitle className="text-sm">{title}</DialogTitle>
          <DialogDescription className="text-xs">{description}</DialogDescription>
        </DialogHeader>

        <form
          aria-busy={isResolving || isSubmitting}
          className="grid min-h-[27rem] grid-rows-[1fr_auto]"
          onSubmit={submitProject}
        >
          <div className="grid content-start gap-4 p-5">
            <div className="flex min-h-6 flex-wrap items-center gap-2">
              {isResolving ? (
                <>
                  <Spinner className="size-3.5" />
                  <span className="text-xs text-muted-foreground">Inspecting selected folder</span>
                </>
              ) : plan ? (
                <>
                  <Badge variant={blocked ? 'destructive' : 'outline'}>
                    {blocked ? 'Blocked' : operationCopy?.badge}
                  </Badge>
                  {plan.allowed && plan.restore_access ? (
                    <span className="text-xs text-muted-foreground">Project access will be restored.</span>
                  ) : null}
                </>
              ) : (
                <Badge variant="destructive">Unavailable</Badge>
              )}
            </div>

            <Field data-invalid={nameError ? true : undefined}>
              <FieldLabel htmlFor="pdo-project-lifecycle-name">Project name</FieldLabel>
              <Input
                aria-invalid={nameError ? true : undefined}
                aria-label="Project name"
                autoFocus={editableName}
                disabled={isResolving || isSubmitting}
                id="pdo-project-lifecycle-name"
                onChange={(event) => {
                  setNameError(null)
                  setName(event.target.value)
                }}
                placeholder="platform-operations"
                readOnly={!editableName}
                required
                title={name || undefined}
                value={name}
              />
              {nameError ? <FieldError>{nameError}</FieldError> : null}
            </Field>

            <Field>
              <FieldLabel htmlFor="pdo-project-lifecycle-path">Selected local path</FieldLabel>
              <Input
                aria-label="Selected local path"
                className="min-w-0 font-mono text-xs"
                id="pdo-project-lifecycle-path"
                readOnly
                title={localPath ?? undefined}
                value={localPath ?? ''}
              />
              <p className="text-xs text-muted-foreground">
                Inspected on this host. The path cannot be edited in this review; this does not
                describe the folder&apos;s permissions.
              </p>
            </Field>

            {plan?.operation === 'reconnect' && plan.previous_path ? (
              <Field>
                <FieldLabel htmlFor="pdo-project-lifecycle-previous-path">Previous path</FieldLabel>
                <Input
                  aria-label="Unavailable previous local path"
                  className="min-w-0 font-mono text-xs"
                  id="pdo-project-lifecycle-previous-path"
                  readOnly
                  title={plan.previous_path}
                  value={plan.previous_path}
                />
                <p className="text-xs text-muted-foreground">Unavailable on this runtime host.</p>
              </Field>
            ) : null}

            {!isResolving && plan && plan.operation !== 'create' ? (
              <Alert variant={blocked ? 'destructive' : 'default'}>
                {blocked ? <CircleAlert /> : <FolderCheck />}
                <AlertTitle>
                  {blocked ? 'No changes were made' : operationCopy?.alertTitle}
                </AlertTitle>
                <AlertDescription>{plan.message}</AlertDescription>
              </Alert>
            ) : null}

            {!isResolving && formError ? (
              <Alert variant="destructive">
                <CircleAlert />
                <AlertTitle>Could not complete folder operation</AlertTitle>
                <AlertDescription>{formError}</AlertDescription>
              </Alert>
            ) : null}
          </div>

          <DialogFooter className="border-t border-border px-5 py-4">
            <Button
              className="active:scale-95"
              disabled={isSubmitting}
              onClick={() => onOpenChange(false)}
              type="button"
              variant="outline"
            >
              {blocked ? 'Back' : 'Cancel'}
            </Button>
            {isResolving ? (
              <Button aria-busy disabled type="button">
                <Spinner />
                Checking…
              </Button>
            ) : plan?.allowed && operationCopy ? (
              <Button
                aria-busy={isSubmitting}
                className="active:scale-95"
                disabled={isSubmitting}
                type="submit"
              >
                {isSubmitting ? <Spinner /> : null}
                {isSubmitting ? operationCopy.submitting : operationCopy.primary}
              </Button>
            ) : null}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function projectNameFromLocalPath(path: string): string {
  const normalized = path.replace(/[\\/]+$/, '').trim()
  if (!normalized) return 'New project'
  const parts = normalized.split(/[/\\]/).filter(Boolean)
  return parts[parts.length - 1] || 'New project'
}
