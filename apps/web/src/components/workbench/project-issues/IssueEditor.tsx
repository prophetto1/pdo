/**
 * Create or edit an issue.
 *
 * Port of OpenAgents `workspace/frontend/components/issues/issue-editor.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c), reduced to the
 * fields PDO's issue API stores: title, description, status, assignee, due date,
 * board and labels. The donor's mention input and attachments are absent because
 * PDO has neither.
 */
import { useEffect, useState } from 'react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { errorMessage } from '@/lib/pdo-api'
import type { IssueStatus, ProjectIssue, ProjectIssueBoard } from '@/lib/project-issues-api'

import { STATUS_LABELS, STATUS_ORDER } from './IssueUi'

export type IssueEditorValues = {
  title: string
  description: string
  status: IssueStatus
  due_date: string
  labels: string
  board_id: string
}

const EMPTY: IssueEditorValues = {
  title: '',
  description: '',
  status: 'open',
  due_date: '',
  labels: '',
  board_id: '',
}

export function issueEditorValues(issue: ProjectIssue): IssueEditorValues {
  return {
    title: issue.title,
    description: issue.description,
    status: issue.status,
    due_date: issue.due_date ?? '',
    labels: issue.labels.join(', '),
    board_id: issue.board_id ?? '',
  }
}

export function IssueEditor({
  open,
  onOpenChange,
  boards,
  initial,
  saving,
  error,
  onSubmit,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  boards: ProjectIssueBoard[]
  initial?: Partial<IssueEditorValues>
  saving: boolean
  error: unknown
  onSubmit: (values: IssueEditorValues) => void
}) {
  const [values, setValues] = useState<IssueEditorValues>({ ...EMPTY, ...initial })

  useEffect(() => {
    if (open) setValues({ ...EMPTY, ...initial })
    // Re-seed only when the dialog opens or the record changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initial?.title, initial?.description, initial?.status])

  const set = <K extends keyof IssueEditorValues>(key: K, value: IssueEditorValues[K]) =>
    setValues((current) => ({ ...current, [key]: value }))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[85dvh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{initial?.title ? 'Edit issue' : 'New issue'}</DialogTitle>
        </DialogHeader>

        {error ? (
          <Alert variant="destructive">
            <AlertTitle>Could not save the issue</AlertTitle>
            <AlertDescription>{errorMessage(error)}</AlertDescription>
          </Alert>
        ) : null}

        <div className="grid min-h-0 gap-3 overflow-y-auto pr-1">
          <FieldGroup className="gap-3">
            <Field>
              <FieldLabel htmlFor="issue-title">Title</FieldLabel>
              <Input
                id="issue-title"
                value={values.title}
                onChange={(event) => set('title', event.target.value)}
                placeholder="What needs to happen"
                maxLength={240}
              />
            </Field>

            <Field>
              <FieldLabel htmlFor="issue-description">Description</FieldLabel>
              <Textarea
                id="issue-description"
                value={values.description}
                onChange={(event) => set('description', event.target.value)}
                rows={6}
                placeholder="Context, acceptance criteria, links…"
              />
            </Field>

            <div className="grid gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="issue-status">Status</FieldLabel>
                <select
                  id="issue-status"
                  value={values.status}
                  onChange={(event) => set('status', event.target.value as IssueStatus)}
                  className="h-8 w-full rounded-lg border border-input bg-background px-2.5 text-sm"
                >
                  {STATUS_ORDER.map((status) => (
                    <option key={status} value={status}>
                      {STATUS_LABELS[status]}
                    </option>
                  ))}
                </select>
              </Field>

              <Field>
                <FieldLabel htmlFor="issue-due">Due date</FieldLabel>
                <Input
                  id="issue-due"
                  type="date"
                  value={values.due_date}
                  onChange={(event) => set('due_date', event.target.value)}
                />
              </Field>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="issue-board">Board</FieldLabel>
                <select
                  id="issue-board"
                  value={values.board_id}
                  onChange={(event) => set('board_id', event.target.value)}
                  className="h-8 w-full rounded-lg border border-input bg-background px-2.5 text-sm"
                >
                  <option value="">No board</option>
                  {boards.map((board) => (
                    <option key={board.id} value={board.id}>
                      {board.name}
                    </option>
                  ))}
                </select>
              </Field>

              <Field>
                <FieldLabel htmlFor="issue-labels">Labels</FieldLabel>
                <Input
                  id="issue-labels"
                  value={values.labels}
                  onChange={(event) => set('labels', event.target.value)}
                  placeholder="comma, separated"
                />
              </Field>
            </div>
          </FieldGroup>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => onSubmit(values)} disabled={!values.title.trim() || saving}>
            {saving ? 'Saving…' : 'Save issue'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
