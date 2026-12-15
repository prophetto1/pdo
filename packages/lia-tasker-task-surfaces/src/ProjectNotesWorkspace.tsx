import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import TaskDescriptionEditor from "../donor/apps/web/src/components/task/task-description-editor";
import { Button } from "../donor/apps/web/src/components/ui/button";
import { Sheet, SheetContent } from "../donor/apps/web/src/components/ui/sheet";
import { Plus, X } from "./adapters/remix-icons";
import { useAuth } from "./adapters/tasker-auth";
import type { TaskerRequestClient } from "./adapters/tasker-client";
import { useTaskerClient } from "./adapters/tasker-client-context";
import { useParams } from "./adapters/tasker-router";
import { useProjectNoteScene } from "./live/lib/project-note-scene";
import { NotesBoard } from "./notes-board/NotesBoard";
import type { NotesBoardElement } from "./notes-board/sticky-element";
import { projectNotesQueryKey } from "./project-notes-query-key";
import { TaskerNoteComposerModal } from "./TaskerNoteComposerModal";

export type ProjectNote = {
  id: string;
  title: string;
  description: string;
  createdByUserId: string;
  createdAt: string;
  updatedAt: string;
  archivedAt?: string | null;
};

export type ProjectNotesWorkspaceProps = {
  projectName: string;
};

const SAVE_DEBOUNCE_MS = 800;

async function notesRequest<T>(
  taskerClient: TaskerRequestClient,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await taskerClient.scopedFetch(path, init);
  if (!response.ok) {
    let detail = `Notes request failed (${response.status})`;
    try {
      const data: unknown = await response.json();
      if (data && typeof data === "object") {
        const record = data as Record<string, unknown>;
        if (typeof record.error === "string") detail = record.error;
        else if (typeof record.message === "string") detail = record.message;
      }
    } catch {
      // Keep the status-based message.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

/**
 * Standalone project Notes workspace.
 *
 * The Excalidraw board and note CRUD still use Lia's scoped Tasker transport,
 * but the workspace owns no Tasker route, task-view switcher, or shortcuts.
 */
export function ProjectNotesWorkspace({
  projectName,
}: ProjectNotesWorkspaceProps) {
  const { workspaceId, projectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  const { membershipRole } = useAuth();
  const canWrite = membershipRole !== null && membershipRole !== "viewer";

  const queryClient = useQueryClient();
  const notesQueryKey = useMemo(
    () => projectNotesQueryKey(workspaceId, projectId),
    [projectId, workspaceId],
  );
  // Archive shelf: false = active notes board; true = archived notes list.
  const [showArchived, setShowArchived] = useState(false);
  const notesQuery = useQuery({
    queryKey: notesQueryKey,
    queryFn: () => notesRequest<ProjectNote[]>(taskerClient, "note"),
  });
  const archivedQueryKey = useMemo(
    () => [...notesQueryKey, "archived"],
    [notesQueryKey],
  );
  const archivedNotesQuery = useQuery({
    enabled: showArchived,
    queryKey: archivedQueryKey,
    queryFn: () =>
      notesRequest<ProjectNote[]>(
        taskerClient,
        "note?includeArchived=true",
      ).then((all) => all.filter((note) => note.archivedAt != null)),
  });
  const invalidateNotes = useCallback(
    () => queryClient.invalidateQueries({ queryKey: notesQueryKey }),
    [notesQueryKey, queryClient],
  );

  const createNote = useMutation({
    mutationFn: (input: { title?: string; description?: string }) =>
      notesRequest<ProjectNote>(taskerClient, "note", {
        method: "POST",
        body: JSON.stringify(input),
      }),
    onSuccess: () => void invalidateNotes(),
  });
  const updateNote = useMutation({
    mutationFn: ({
      noteId,
      input,
    }: {
      noteId: string;
      input: { title?: string; description?: string };
    }) =>
      notesRequest<ProjectNote>(
        taskerClient,
        `note/${encodeURIComponent(noteId)}`,
        {
        method: "PATCH",
        body: JSON.stringify(input),
        },
      ),
    onSuccess: () => void invalidateNotes(),
  });
  const archiveNote = useMutation({
    mutationFn: (noteId: string) =>
      notesRequest<ProjectNote>(
        taskerClient,
        `note/${encodeURIComponent(noteId)}`,
        {
        method: "DELETE",
        },
      ),
    onSuccess: () => void invalidateNotes(),
  });
  const restoreNote = useMutation({
    mutationFn: (noteId: string) =>
      notesRequest<ProjectNote>(
        taskerClient,
        `note/${encodeURIComponent(noteId)}/restore`,
        {
          method: "POST",
        },
      ),
    onSuccess: () => void invalidateNotes(),
  });

  const [composerOpen, setComposerOpen] = useState(false);
  const [openNoteId, setOpenNoteId] = useState<string | null>(null);
  // An archived note opens from the shelf too: resolve against both the
  // active and the archived lists (either may hold the record).
  const openNote =
    notesQuery.data?.find((note) => note.id === openNoteId) ??
    archivedNotesQuery.data?.find((note) => note.id === openNoteId) ??
    null;
  const notes = notesQuery.data ?? [];

  return (
    <div
      className="flex h-full min-h-0 w-full flex-col overflow-hidden"
      data-project-notes-workspace=""
    >
      <div
        className="flex h-11 shrink-0 items-center justify-between border-b border-border bg-background px-3"
        data-project-notes-toolbar=""
      >
        <div className="flex items-center gap-1.5">
          <h2 className="mr-1 text-sm font-medium text-foreground">Notes</h2>
          <Button
            aria-pressed={showArchived}
            className="h-7 gap-1.5 px-2.5 text-xs font-medium"
            onClick={() => setShowArchived((value) => !value)}
            size="sm"
            variant={showArchived ? "default" : "ghost"}
            data-project-notes-archive-toggle=""
          >
            {showArchived ? "View active" : "Archive"}
          </Button>
          {canWrite && !showArchived ? (
            <Button
              className="h-7 gap-1.5 px-2.5 text-xs font-medium"
              onClick={() => setComposerOpen(true)}
              size="sm"
              variant="outline"
            >
              <Plus className="size-3" />
              New note
            </Button>
          ) : null}
        </div>
      </div>

      <div
        className="flex min-h-0 flex-1 flex-col overflow-hidden"
        data-lia-tasker-notes-board-mode="excalidraw"
        data-project-notes-board-mode="excalidraw"
      >
        {showArchived ? (
          <ProjectNotesArchiveShelf
            archiveQuery={archivedNotesQuery}
            canWrite={canWrite}
            onOpenNote={setOpenNoteId}
            onRestore={async (noteId) => {
              await restoreNote.mutateAsync(noteId);
            }}
          />
        ) : notesQuery.isPending ? (
          <div className="flex flex-1 items-center justify-center px-6 text-sm text-muted-foreground">
            Loading notes board...
          </div>
        ) : notesQuery.isError ? (
          <div className="flex flex-1 items-center justify-center px-6 text-center text-sm text-muted-foreground">
            {notesQuery.error instanceof Error
              ? notesQuery.error.message
              : "Notes could not be loaded."}
          </div>
        ) : !workspaceId || !projectId ? (
          <div className="flex flex-1 items-center justify-center px-6 text-sm text-muted-foreground">
            Project scope is required for the notes board.
          </div>
        ) : (
          <NotesBoard
            canWrite={canWrite}
            notes={notes}
            onOpenNote={setOpenNoteId}
            organizationPublicId={workspaceId}
            projectPublicId={projectId}
          />
        )}
      </div>

      <ProjectNoteSheet
        canWrite={canWrite}
        note={openNote}
        organizationPublicId={workspaceId}
        projectPublicId={projectId}
        onArchive={async (noteId) => {
          await archiveNote.mutateAsync(noteId);
          setOpenNoteId(null);
        }}
        onClose={() => setOpenNoteId(null)}
        onSave={(noteId, input) => updateNote.mutate({ noteId, input })}
        saving={updateNote.isPending}
      />

      <TaskerNoteComposerModal
        onClose={() => setComposerOpen(false)}
        onSubmit={async (input) => {
          await createNote.mutateAsync(input);
        }}
        open={composerOpen}
        organizationPublicId={workspaceId}
        projectName={projectName.trim() || "Project"}
        projectPublicId={projectId}
      />
    </div>
  );
}

/** Half-screen project-note editor; edits debounce and flush on close/unmount. */
function ProjectNoteSheet({
  canWrite,
  note,
  organizationPublicId,
  projectPublicId,
  onArchive,
  onClose,
  onSave,
  saving,
}: {
  canWrite: boolean;
  note: ProjectNote | null;
  organizationPublicId: string | null;
  projectPublicId: string | null;
  onArchive: (noteId: string) => Promise<void>;
  onClose: () => void;
  onSave: (
    noteId: string,
    input: { title: string; description: string },
  ) => void;
  saving: boolean;
}) {
  // Write/Draw mode switch (owner-locked definition): one editor at a time.
  const [editorMode, setEditorMode] = useState<"write" | "draw">("write");
  const { loadLocalCache, saveScene, sceneQuery } = useProjectNoteScene({
    enabled: editorMode === "draw",
    organizationPublicId,
    projectPublicId,
  });
  // Keep the last note during the close animation, like the task sheet.
  const [currentNote, setCurrentNote] = useState<ProjectNote | null>(note);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const seededNoteIdRef = useRef<string | null>(null);
  const lastSavedRef = useRef<{ title: string; description: string } | null>(
    null,
  );
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingSaveRef = useRef<{
    noteId: string;
    title: string;
    description: string;
  } | null>(null);

  useEffect(() => {
    if (note) {
      setCurrentNote(note);
      // Refetches replace the object; reseed only when another note opens.
      if (seededNoteIdRef.current !== note.id) {
        seededNoteIdRef.current = note.id;
        setDraftTitle(note.title);
        setDraftDescription(note.description);
        lastSavedRef.current = {
          title: note.title,
          description: note.description,
        };
      }
      return;
    }
    const timer = setTimeout(() => {
      setCurrentNote(null);
      seededNoteIdRef.current = null;
      lastSavedRef.current = null;
    }, 300);
    return () => clearTimeout(timer);
  }, [note]);

  const flushSave = useCallback(
    (noteId: string, title: string, description: string) => {
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      pendingSaveRef.current = null;
      const lastSaved = lastSavedRef.current;
      if (
        lastSaved &&
        lastSaved.title === title &&
        lastSaved.description === description
      ) {
        return;
      }
      lastSavedRef.current = { title, description };
      onSave(noteId, { title, description });
    },
    [onSave],
  );

  const flushSaveRef = useRef(flushSave);
  flushSaveRef.current = flushSave;

  const scheduleSave = useCallback(
    (noteId: string, title: string, description: string) => {
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
      pendingSaveRef.current = { noteId, title, description };
      saveTimerRef.current = setTimeout(
        () => flushSave(noteId, title, description),
        SAVE_DEBOUNCE_MS,
      );
    },
    [flushSave],
  );

  useEffect(
    () => () => {
      const pendingSave = pendingSaveRef.current;
      if (pendingSave) {
        flushSaveRef.current(
          pendingSave.noteId,
          pendingSave.title,
          pendingSave.description,
        );
      }
    },
    [],
  );

  const handleClose = () => {
    if (currentNote) flushSave(currentNote.id, draftTitle, draftDescription);
    onClose();
  };

  return (
    <Sheet open={!!note} onOpenChange={(open) => !open && handleClose()}>
      <SheetContent
        className="w-full max-w-full gap-0 p-0 sm:max-w-lg md:max-w-2xl lg:max-w-4xl [&>button]:hidden"
        data-lia-tasker-note-sheet=""
        data-project-note-sheet=""
        side="right"
      >
        <div className="flex shrink-0 items-center justify-between border-b border-border bg-background px-4 py-2.5">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-muted-foreground">
              Note
            </span>
            <div
              className="flex items-center rounded-md border border-border p-0.5"
              data-project-note-mode-switch=""
              role="tablist"
            >
              <button
                aria-selected={editorMode === "write"}
                className={
                  editorMode === "write"
                    ? "rounded bg-background px-2 py-0.5 text-xs font-medium text-foreground shadow-sm"
                    : "rounded px-2 py-0.5 text-xs text-muted-foreground hover:text-foreground"
                }
                onClick={() => setEditorMode("write")}
                role="tab"
                type="button"
              >
                Write
              </button>
              <button
                aria-selected={editorMode === "draw"}
                className={
                  editorMode === "draw"
                    ? "rounded bg-background px-2 py-0.5 text-xs font-medium text-foreground shadow-sm"
                    : "rounded px-2 py-0.5 text-xs text-muted-foreground hover:text-foreground"
                }
                onClick={() => setEditorMode("draw")}
                role="tab"
                type="button"
              >
                Draw
              </button>
            </div>
            {saving ? (
              <span className="text-xs text-muted-foreground">Saving…</span>
            ) : null}
          </div>
          <div className="flex items-center gap-1">
            {canWrite && currentNote ? (
              <Button
                className="text-muted-foreground hover:text-destructive"
                onClick={() => void onArchive(currentNote.id)}
                size="sm"
                variant="ghost"
              >
                Archive
              </Button>
            ) : null}
            <Button
              aria-label="Close note"
              className="text-foreground"
              onClick={handleClose}
              size="sm"
              variant="ghost"
            >
              <X className="size-4" />
            </Button>
          </div>
        </div>

        {editorMode === "write" ? (
        <div
          className="flex min-h-0 flex-1 flex-col overflow-hidden"
          key={currentNote?.id}
        >
          <div className="min-h-0 flex-1 overflow-y-auto">
            <div className="flex flex-col gap-3 px-4 py-4">
              <input
                aria-label="Note title"
                className="w-full bg-transparent text-2xl font-semibold leading-tight tracking-tight text-foreground outline-none placeholder:text-muted-foreground"
                onBlur={() =>
                  currentNote &&
                  flushSave(currentNote.id, draftTitle, draftDescription)
                }
                onChange={(event) => {
                  setDraftTitle(event.target.value);
                  if (currentNote) {
                    scheduleSave(
                      currentNote.id,
                      event.target.value,
                      draftDescription,
                    );
                  }
                }}
                placeholder="Untitled"
                readOnly={!canWrite}
                value={draftTitle}
              />
              <TaskDescriptionEditor
                onChange={(value: string) => {
                  setDraftDescription(value);
                  if (currentNote) {
                    scheduleSave(currentNote.id, draftTitle, value);
                  }
                }}
                parsePlainTextMarkdownOnPaste
                placeholder="Write the note"
                readOnly={!canWrite}
                value={draftDescription}
              />
            </div>
          </div>
        </div>
      ) : (
        <NoteSceneCanvas
          canWrite={canWrite}
          loadLocalCache={loadLocalCache}
          onSaveScene={(elements) =>
            saveScene.mutate({
              elements,
              expectedVersion: sceneQuery.data?.version ?? 0,
            })
          }
          sceneQuery={sceneQuery}
          saving={saveScene.isPending}
        />
      )}
      </SheetContent>
    </Sheet>
  );
}

/**
 * Draw-mode canvas pane: full-bleed Excalidraw paper for this note.
 * Scene round-trips through the scoped /api/note-scene endpoints; no sticky
 * bindings — the canvas is paper, not a pinboard (owner-locked definition).
 */
function NoteSceneCanvas({
  canWrite,
  loadLocalCache,
  onSaveScene,
  sceneQuery,
  saving,
}: {
  canWrite: boolean;
  loadLocalCache: () => unknown;
  onSaveScene: (elements: unknown) => void;
  sceneQuery: {
    isPending: boolean;
    isError: boolean;
    error: unknown;
    data: { elements: unknown; version: number } | null | undefined;
  };
  saving: boolean;
}) {
  const [elements, setElements] = useState<unknown>(null);
  const [loadedSource, setLoadedSource] = useState<string>("");

  useEffect(() => {
    if (sceneQuery.isPending) return;
    if (sceneQuery.data) {
      setElements(sceneQuery.data.elements ?? []);
      setLoadedSource("server");
      return;
    }
    if (!sceneQuery.isError) {
      const cached = loadLocalCache();
      setElements(cached ?? []);
      setLoadedSource(cached ? "cache" : "empty");
    }
  }, [loadLocalCache, sceneQuery]);

  if (sceneQuery.isPending) {
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center text-sm text-muted-foreground">
        Loading canvas...
      </div>
    );
  }
  if (sceneQuery.isError) {
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center px-6 text-center text-sm text-muted-foreground">
        {sceneQuery.error instanceof Error
          ? sceneQuery.error.message
          : "Canvas could not be loaded."}
      </div>
    );
  }

  return (
    <div
      className="flex min-h-0 flex-1 flex-col overflow-hidden"
      data-project-note-scene-canvas=""
      data-scene-source={loadedSource}
    >
      <div className="flex shrink-0 items-center justify-between px-4 py-1.5 text-xs text-muted-foreground">
        <span>Draw mode — this canvas is this note&apos;s paper.</span>
        <span>{saving ? "Saving…" : canWrite ? "Ready" : "Read-only"}</span>
      </div>
      <div className="min-h-0 flex-1">
        <NotesBoard
          canWrite={canWrite}
          notes={[]}
          onChangeElements={(next: readonly NotesBoardElement[]) => {
            setElements(next);
            onSaveScene(next);
          }}
          organizationPublicId="paper"
          projectPublicId="paper"
          onOpenNote={() => undefined}
          sceneElements={elements}
        />
      </div>
    </div>
  );
}

/** Archived notes shelf: read-only list with restore, rendered in place of the board. */
function ProjectNotesArchiveShelf({
  archiveQuery,
  canWrite,
  onOpenNote,
  onRestore,
}: {
  archiveQuery: {
    isPending: boolean;
    isError: boolean;
    error: unknown;
    data: ProjectNote[] | undefined;
  };
  canWrite: boolean;
  onOpenNote: (noteId: string) => void;
  onRestore: (noteId: string) => Promise<void>;
}) {
  const [restoringId, setRestoringId] = useState<string | null>(null);

  return (
    <div
      className="flex min-h-0 flex-1 flex-col overflow-y-auto"
      data-project-notes-archive-shelf=""
    >
      {archiveQuery.isPending ? (
        <div className="flex flex-1 items-center justify-center px-6 text-sm text-muted-foreground">
          Loading archived notes...
        </div>
      ) : archiveQuery.isError ? (
        <div className="flex flex-1 items-center justify-center px-6 text-center text-sm text-muted-foreground">
          {archiveQuery.error instanceof Error
            ? archiveQuery.error.message
            : "Archived notes could not be loaded."}
        </div>
      ) : (archiveQuery.data ?? []).length === 0 ? (
        <div className="flex flex-1 items-center justify-center px-6 text-center text-sm text-muted-foreground">
          No archived notes. Notes you archive appear here and can be restored.
        </div>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {(archiveQuery.data ?? []).map((note) => (
            <li
              className="flex items-center justify-between gap-3 px-4 py-3"
              data-project-notes-archived-row=""
              key={note.id}
            >
              <button
                className="min-w-0 flex-1 text-left"
                onClick={() => onOpenNote(note.id)}
                type="button"
              >
                <span className="block truncate text-sm font-medium text-foreground">
                  {note.title || "Untitled"}
                </span>
                <span className="block truncate text-xs text-muted-foreground">
                  {note.description
                    ? note.description.replace(/[#*`>\-[\]()]/g, "").slice(0, 120)
                    : "Empty note"}
                </span>
              </button>
              {canWrite ? (
                <Button
                  className="h-7 shrink-0 px-2.5 text-xs font-medium"
                  disabled={restoringId === note.id}
                  onClick={async () => {
                    setRestoringId(note.id);
                    try {
                      await onRestore(note.id);
                    } finally {
                      setRestoringId(null);
                    }
                  }}
                  size="sm"
                  variant="outline"
                >
                  {restoringId === note.id ? "Restoring…" : "Restore"}
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default ProjectNotesWorkspace;
