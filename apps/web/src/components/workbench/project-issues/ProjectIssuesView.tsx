/**
 * Project Issues surface.
 *
 * Port of OpenAgents `workspace/frontend/components/issues/issues-view.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): header with a
 * "New issue" action, board tabs, the status/search/view toolbar, a list or
 * board-column body, and the issue open beside the list in a split pane.
 *
 * Not carried over: deep links, unread signals, pagination beyond the first page,
 * board create/rename/delete UI, attachments, mentions, participants and agent
 * progress.
 */
import { useMemo, useState } from 'react'
import { CircleDot, LayoutGrid, List, Plus, Search } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import {
  useCreateProjectIssue,
  useIssueBoards,
  useProjectIssues,
  useUpdateProjectIssue,
} from '@/hooks/use-project-issues'
import { errorMessage } from '@/lib/pdo-api'
import type {
  CreateProjectIssueInput,
  IssueStatus,
  ProjectIssue,
  UpdateProjectIssueInput,
} from '@/lib/project-issues-api'

import { IssueDetail } from './IssueDetail'
import { IssueEditor, issueEditorValues, type IssueEditorValues } from './IssueEditor'
import { IssueRow } from './IssueRow'
import { STATUS_LABELS, STATUS_ORDER, StatusIcon } from './IssueUi'

type StatusFilter = 'all' | IssueStatus
type ViewMode = 'list' | 'board'

export function ProjectIssuesView({
  organizationPublicId,
  projectPublicId,
}: {
  organizationPublicId: string
  projectPublicId: string
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [boardId, setBoardId] = useState<string>('all')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [query, setQuery] = useState('')
  const [view, setView] = useState<ViewMode>('list')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<ProjectIssue | null>(null)

  const boards = useIssueBoards(organizationPublicId, projectPublicId)
  const issues = useProjectIssues(organizationPublicId, projectPublicId, {
    status: status === 'all' ? undefined : status,
    search: query,
    boardId,
  })
  const createIssue = useCreateProjectIssue(organizationPublicId, projectPublicId)
  const updateIssue = useUpdateProjectIssue(
    organizationPublicId,
    projectPublicId,
    editing?.id ?? '',
  )

  const items = issues.data ?? []
  const split = view === 'list' && selectedId !== null

  const columns = useMemo<IssueStatus[]>(
    () => (status === 'all' ? ['open', 'in_progress'] : [status as IssueStatus]),
    [status],
  )

  const openCreate = () => {
    setEditing(null)
    setEditorOpen(true)
  }

  const submit = (values: IssueEditorValues) => {
    const payload: CreateProjectIssueInput = {
      title: values.title.trim(),
      description: values.description,
      status: values.status,
      due_date: values.due_date || null,
      board_id: values.board_id || null,
      labels: values.labels
        .split(',')
        .map((label) => label.trim())
        .filter(Boolean),
    }
    if (editing) {
      updateIssue.mutate(payload as UpdateProjectIssueInput, {
        onSuccess: () => {
          setEditorOpen(false)
          setEditing(null)
        },
      })
      return
    }
    createIssue.mutate(payload, {
      onSuccess: (issue) => {
        setEditorOpen(false)
        setSelectedId(issue.id)
      },
    })
  }

  const renderRow = (issue: ProjectIssue, asCard = false) => (
    <IssueRow
      key={issue.id}
      issue={issue}
      asCard={asCard}
      isSelected={split && selectedId === issue.id}
      onSelect={() => {
        setSelectedId(issue.id)
        setView('list')
      }}
    />
  )

  return (
    <section aria-label="Project Issues" className="@container/issues flex h-full min-h-0 min-w-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Badge variant="outline">{items.length}</Badge>
        </div>
        <Button size="sm" className="shrink-0" onClick={openCreate}>
          <Plus aria-hidden />
          New issue
        </Button>
      </header>

      <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-2">
        <ToggleGroup
          type="single"
          size="sm"
          value={boardId}
          onValueChange={(next) => {
            const picked = Array.isArray(next) ? next[0] : next
            if (picked) {
              setBoardId(picked)
              setSelectedId(null)
            }
          }}
          className="no-scrollbar w-full justify-start overflow-x-auto sm:w-auto"
        >
          <ToggleGroupItem value="all" className="shrink-0 text-xs">
            All boards
          </ToggleGroupItem>
          {(boards.data ?? []).map((board) => (
            <ToggleGroupItem key={board.id} value={board.id} className="shrink-0 text-xs">
              {board.name}
              <span className="ml-1 text-muted-foreground tabular-nums">{board.issue_count}</span>
            </ToggleGroupItem>
          ))}
        </ToggleGroup>

        <ToggleGroup
          type="single"
          size="sm"
          value={status}
          onValueChange={(next) => {
            const picked = Array.isArray(next) ? next[0] : next
            if (picked) {
              setStatus(picked as StatusFilter)
              setSelectedId(null)
            }
          }}
          className="no-scrollbar justify-start overflow-x-auto"
        >
          <ToggleGroupItem value="all" className="shrink-0 text-xs">
            All statuses
          </ToggleGroupItem>
          {STATUS_ORDER.map((value) => (
            <ToggleGroupItem key={value} value={value} className="shrink-0 text-xs">
              <StatusIcon status={value} />
              {STATUS_LABELS[value]}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>

        <div className="relative ms-auto w-48 shrink-0">
          <Search
            aria-hidden
            className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            aria-label="Search issues"
            placeholder="Search issues"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            className="h-8 pl-7"
          />
        </div>

        <ToggleGroup
          type="single"
          size="sm"
          value={view}
          onValueChange={(next) => {
            const picked = Array.isArray(next) ? next[0] : next
            if (picked) {
              setView(picked as ViewMode)
              setSelectedId(null)
            }
          }}
        >
          <ToggleGroupItem value="list" aria-label="List view" className="shrink-0">
            <List />
          </ToggleGroupItem>
          <ToggleGroupItem value="board" aria-label="Board view" className="shrink-0">
            <LayoutGrid />
          </ToggleGroupItem>
        </ToggleGroup>
      </div>

      <div className="flex min-h-0 flex-1">
        <div
          className={
            split
              ? 'hidden min-h-0 min-w-0 overflow-auto border-r @3xl/issues:block @3xl/issues:w-[40%] @3xl/issues:flex-none'
              : 'min-h-0 min-w-0 flex-1 overflow-auto'
          }
          aria-busy={issues.isPending}
        >
          {issues.isError ? (
            <div className="p-5 sm:p-8">
              <Alert variant="destructive">
                <AlertTitle>Could not load issues</AlertTitle>
                <AlertDescription>{errorMessage(issues.error)}</AlertDescription>
              </Alert>
            </div>
          ) : issues.isPending ? (
            <div className="flex flex-col gap-3 p-5 sm:p-8">
              {Array.from({ length: 5 }).map((_, index) => (
                <Skeleton key={index} className="h-16 w-full" />
              ))}
            </div>
          ) : items.length === 0 ? (
            <Empty className="mx-auto max-w-sm px-6 py-24">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <CircleDot />
                </EmptyMedia>
                <EmptyTitle>
                  {query || status !== 'all' ? 'No issues match' : 'No issues yet'}
                </EmptyTitle>
                <EmptyDescription>
                  {query || status !== 'all'
                    ? 'Nothing matches the current search, status or board.'
                    : 'Open the first issue to start tracking work in this project.'}
                </EmptyDescription>
              </EmptyHeader>
              {!(query || status !== 'all') && (
                <EmptyContent>
                  <Button variant="outline" size="sm" onClick={openCreate}>
                    <Plus aria-hidden />
                    New issue
                  </Button>
                </EmptyContent>
              )}
            </Empty>
          ) : view === 'board' ? (
            <div className="grid min-h-full grid-cols-1 gap-6 bg-muted/15 p-5 sm:px-8 sm:py-6 sm:grid-cols-2">
              {columns.map((value) => {
                const column = items.filter((issue) => issue.status === value)
                return (
                  <section key={value} className="min-w-0">
                    <div className="mb-4 flex items-center gap-2.5 px-1">
                      <StatusIcon status={value} />
                      <h2 className="text-xs font-medium">{STATUS_LABELS[value]}</h2>
                      <Badge variant="secondary" className="tabular-nums">
                        {column.length}
                      </Badge>
                    </div>
                    <div className="flex flex-col gap-3">
                      {column.map((issue) => renderRow(issue, true))}
                      {column.length === 0 && (
                        <Empty className="border border-dashed border-border/60 px-4 py-8">
                          <EmptyDescription className="text-xs">Nothing here</EmptyDescription>
                        </Empty>
                      )}
                    </div>
                  </section>
                )
              })}
            </div>
          ) : (
            <div className="divide-y divide-border/60">{items.map((issue) => renderRow(issue))}</div>
          )}
        </div>

        {split && (
          <section className="min-h-0 min-w-0 flex-1" aria-label="Issue">
            {selectedId ? (
              <IssueDetail
                key={selectedId}
                organizationPublicId={organizationPublicId}
                projectPublicId={projectPublicId}
                issueId={selectedId}
                embedded
                onBack={() => setSelectedId(null)}
                onEdit={(issue) => {
                  setEditing(issue)
                  setEditorOpen(true)
                }}
              />
            ) : null}
          </section>
        )}
      </div>

      <IssueEditor
        open={editorOpen}
        onOpenChange={(open) => {
          setEditorOpen(open)
          if (!open) setEditing(null)
        }}
        boards={boards.data ?? []}
        initial={editing ? issueEditorValues(editing) : undefined}
        saving={createIssue.isPending || updateIssue.isPending}
        error={createIssue.error ?? updateIssue.error}
        onSubmit={submit}
      />
    </section>
  )
}
