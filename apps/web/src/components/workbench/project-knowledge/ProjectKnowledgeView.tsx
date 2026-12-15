/**
 * Project Knowledge surface.
 *
 * Port of OpenAgents `workspace/frontend/components/knowledge/knowledge-view.tsx`,
 * `knowledge-list.tsx`, `knowledge-entry-row.tsx` and `knowledge-editor.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): knowledge-base
 * tabs, a folder/entry list, and the note editor beside it.
 *
 * Omitted: export, document upload, and the tree drag-and-drop the donor offers —
 * PDO's project knowledge currently stores folders and text entries only.
 */
import { useEffect, useRef, useState } from 'react'
import { FileText, Folder, FolderPlus, Plus, Save } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import {
  useCreateKnowledgeBase,
  useCreateKnowledgeEntry,
  useDeleteKnowledgeEntry,
  useProjectKnowledgeBases,
  useProjectKnowledgeEntries,
  useUpdateKnowledgeEntry,
} from '@/hooks/use-project-knowledge'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectKnowledgeEntry } from '@/lib/project-knowledge-api'

import { relativeTime } from '../project-issues/IssueUi'

export function ProjectKnowledgeView({
  organizationPublicId,
  projectPublicId,
}: {
  organizationPublicId: string
  projectPublicId: string
}) {
  const bases = useProjectKnowledgeBases(organizationPublicId, projectPublicId)
  const [baseId, setBaseId] = useState<string | null>(null)
  const activeBaseId = baseId ?? bases.data?.[0]?.id ?? null

  const entries = useProjectKnowledgeEntries(organizationPublicId, projectPublicId, activeBaseId)
  const [selection, setSelection] = useState<ProjectKnowledgeEntry | null>(null)
  const selected = selection?.knowledge_base_id === activeBaseId ? selection : null
  const selectionRequest = useRef(0)
  const listRef = useRef<HTMLDivElement>(null)
  const nextPageRef = useRef<HTMLLIElement>(null)
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [baseDialogOpen, setBaseDialogOpen] = useState(false)
  const [baseName, setBaseName] = useState('')

  const createBase = useCreateKnowledgeBase(organizationPublicId, projectPublicId)
  const createEntry = useCreateKnowledgeEntry(
    organizationPublicId,
    projectPublicId,
    activeBaseId ?? '',
  )
  const updateEntry = useUpdateKnowledgeEntry(
    organizationPublicId,
    projectPublicId,
    activeBaseId ?? '',
    selected?.id ?? '',
  )
  const removeEntry = useDeleteKnowledgeEntry(
    organizationPublicId,
    projectPublicId,
    activeBaseId ?? '',
  )

  const items = entries.data ?? []
  const { fetchNextPage, hasNextPage, isFetching, isFetchNextPageError } = entries
  useEffect(() => {
    const root = listRef.current
    const nextPage = nextPageRef.current
    if (!hasNextPage || isFetching || isFetchNextPageError || !root || !nextPage) return

    const observer = new IntersectionObserver(([entry]) => {
      if (!entry?.isIntersecting) return
      observer.disconnect()
      void fetchNextPage({ cancelRefetch: false })
    }, { root, rootMargin: '0px 0px 160px' })
    observer.observe(nextPage)
    return () => observer.disconnect()
  }, [activeBaseId, fetchNextPage, hasNextPage, isFetching, isFetchNextPageError])

  const pickBase = (nextBaseId: string) => {
    selectionRequest.current += 1
    setBaseId(nextBaseId)
    setSelection(null)
  }

  const openEntry = (entry: ProjectKnowledgeEntry) => {
    selectionRequest.current += 1
    setSelection(entry)
    setTitle(entry.title)
    setContent(entry.content)
  }

  const newNote = () => {
    if (!activeBaseId) return
    const request = ++selectionRequest.current
    createEntry.mutate(
      { kind: 'entry', title: 'Untitled note', content: '' },
      {
        onSuccess: (entry) => {
          if (selectionRequest.current === request) openEntry(entry)
        },
      },
    )
  }

  const save = () => {
    if (!selected) return
    updateEntry.mutate(
      { title: title.trim() || selected.title, content },
      { onSuccess: (saved) => setSelection((current) => current?.id === saved.id ? saved : current) },
    )
  }

  return (
    <section aria-label="Project Knowledge" className="flex h-full min-h-0 min-w-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Badge variant="outline">{items.length}</Badge>
        </div>
        <Button variant="outline" size="sm" onClick={() => setBaseDialogOpen(true)}>
          <FolderPlus aria-hidden />
          New knowledge base
        </Button>
        <Button size="sm" onClick={newNote} disabled={!activeBaseId || createEntry.isPending}>
          <Plus aria-hidden />
          New note
        </Button>
      </header>

      {bases.isError ? (
        <div className="p-5">
          <Alert variant="destructive">
            <AlertTitle>Could not load knowledge bases</AlertTitle>
            <AlertDescription>{errorMessage(bases.error)}</AlertDescription>
          </Alert>
        </div>
      ) : bases.isPending ? (
        <div className="p-5">
          <Skeleton className="h-8 w-64" />
        </div>
      ) : (bases.data?.length ?? 0) === 0 ? (
        <Empty className="mx-auto max-w-sm px-6 py-24">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Folder />
            </EmptyMedia>
            <EmptyTitle>No knowledge base yet</EmptyTitle>
            <EmptyDescription>
              Create one to start collecting notes and folders for this project.
            </EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            <Button variant="outline" size="sm" onClick={() => setBaseDialogOpen(true)}>
              <FolderPlus aria-hidden />
              New knowledge base
            </Button>
          </EmptyContent>
        </Empty>
      ) : (
        <>
          <div className="shrink-0 border-b px-4 py-2">
            <ToggleGroup
              type="single"
              size="sm"
              value={activeBaseId ?? ''}
              onValueChange={(next) => {
                const picked = Array.isArray(next) ? next[0] : next
                if (picked) pickBase(picked)
              }}
              className="no-scrollbar w-full justify-start overflow-x-auto"
            >
              {(bases.data ?? []).map((base) => (
                <ToggleGroupItem key={base.id} value={base.id} className="shrink-0 text-xs">
                  {base.name}
                  <span className="ml-1 text-muted-foreground tabular-nums">
                    {base.document_count}
                  </span>
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          </div>

          <div className="flex min-h-0 flex-1">
            <div ref={listRef} className="min-h-0 min-w-0 flex-1 overflow-auto border-r sm:max-w-sm">
              {entries.isPending ? (
                <div className="flex flex-col gap-2 p-4">
                  {Array.from({ length: 4 }).map((_, index) => (
                    <Skeleton key={index} className="h-10 w-full" />
                  ))}
                </div>
              ) : entries.isLoadingError ? (
                <div className="p-4">
                  <Alert variant="destructive">
                    <AlertTitle>Could not load notes</AlertTitle>
                    <AlertDescription>{errorMessage(entries.error)}</AlertDescription>
                  </Alert>
                </div>
              ) : items.length === 0 ? (
                <p className="p-4 text-sm text-muted-foreground">
                  This knowledge base is empty. Add a note to start it.
                </p>
              ) : (
                <ul className="divide-y">
                  {items.map((entry) => (
                    <li key={entry.id}>
                      <button
                        type="button"
                        onClick={() => openEntry(entry)}
                        className={
                          selected?.id === entry.id
                            ? 'flex w-full items-start gap-3 bg-accent px-4 py-3 text-left'
                            : 'flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-muted/40'
                        }
                      >
                        {entry.kind === 'folder' ? (
                          <Folder aria-hidden className="mt-0.5 size-4 text-muted-foreground" />
                        ) : (
                          <FileText aria-hidden className="mt-0.5 size-4 text-muted-foreground" />
                        )}
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm font-medium">{entry.title}</span>
                          <span className="block truncate text-xs text-muted-foreground">
                            {entry.parent_path || '/'} · updated {relativeTime(entry.updated_at)}
                          </span>
                        </span>
                      </button>
                    </li>
                  ))}
                  {isFetchNextPageError ? (
                    <li className="p-4">
                      <Button variant="outline" size="sm" disabled={isFetching} onClick={() => void fetchNextPage()}>
                        Retry loading notes
                      </Button>
                    </li>
                  ) : hasNextPage ? (
                    <li ref={nextPageRef} aria-hidden="true" className="h-px" />
                  ) : null}
                </ul>
              )}
            </div>

            <div className="min-h-0 min-w-0 flex-1 overflow-auto">
              {selected ? (
                <div className="flex h-full flex-col gap-3 p-4">
                  <div className="flex items-center gap-2">
                    <Input
                      aria-label="Entry title"
                      value={title}
                      onChange={(event) => setTitle(event.target.value)}
                      className="h-8 flex-1"
                    />
                    <Button size="sm" onClick={save} disabled={updateEntry.isPending}>
                      <Save aria-hidden />
                      {updateEntry.isPending ? 'Saving…' : 'Save'}
                    </Button>
                    <Button
                      size="sm"
                      variant="destructive"
                      onClick={() =>
                        removeEntry.mutate(selected.id, {
                          onSuccess: (_result, deletedId) =>
                            setSelection((current) => current?.id === deletedId ? null : current),
                        })
                      }
                      disabled={removeEntry.isPending}
                    >
                      Delete
                    </Button>
                  </div>
                  {updateEntry.isError || removeEntry.isError ? (
                    <Alert variant="destructive">
                      <AlertTitle>Could not save the note</AlertTitle>
                      <AlertDescription>
                        {errorMessage(updateEntry.error ?? removeEntry.error)}
                      </AlertDescription>
                    </Alert>
                  ) : null}
                  <Textarea
                    aria-label="Note content"
                    value={content}
                    onChange={(event) => setContent(event.target.value)}
                    className="min-h-0 flex-1 resize-none font-mono text-xs"
                    placeholder="Write the note…"
                  />
                </div>
              ) : (
                <div className="flex h-full items-center justify-center px-6 text-center text-sm text-muted-foreground">
                  Select a note, or add one.
                </div>
              )}
            </div>
          </div>
        </>
      )}

      <Dialog open={baseDialogOpen} onOpenChange={setBaseDialogOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>New knowledge base</DialogTitle>
          </DialogHeader>
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="kb-name">Name</FieldLabel>
              <Input
                id="kb-name"
                value={baseName}
                onChange={(event) => setBaseName(event.target.value)}
                placeholder="Project handbook"
                maxLength={160}
              />
            </Field>
          </FieldGroup>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBaseDialogOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!baseName.trim() || createBase.isPending}
              onClick={() =>
                createBase.mutate(
                  { name: baseName.trim() },
                  {
                    onSuccess: (base) => {
                      pickBase(base.id)
                      setBaseName('')
                      setBaseDialogOpen(false)
                    },
                  },
                )
              }
            >
              {createBase.isPending ? 'Creating…' : 'Create'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  )
}
