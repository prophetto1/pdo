/**
 * Notes board host: Excalidraw as the paper/canvas, Tasker notes as yellow stickies.
 *
 * Interaction design (the hard problem):
 * - Stickies are *scene elements* → pan/zoom is free (no HTML overlay matrix sync).
 * - Modes draw | arrange + sticky locks separate pen strokes from sticky open/move.
 * - Sticky open uses scene-space hit test on pointerDown.origin (already scene coords).
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  applyStickyInteractionLocks,
  arrangeToolAppStatePatch,
  drawToolAppStatePatch,
  hitTestStickyNoteId,
  modeFromActiveTool,
  registerStickyOpenPointer,
  shouldTrackStickyOpenPointer,
  type NotesBoardInteractionMode,
  type StickyOpenTracker,
} from "./board-interaction";
import {
  loadNotesBoardScene,
  saveNotesBoardScene,
} from "./scene-storage";
import {
  noteIdFromSticky,
  reconcileSceneWithNotes,
  type NoteStickySource,
  type NotesBoardElement,
} from "./sticky-element";

const SAVE_DEBOUNCE_MS = 500;

type ExcalidrawAppState = {
  selectedElementIds: Record<string, boolean>;
  activeTool?: { type?: string; [key: string]: unknown };
  scrollX?: number;
  scrollY?: number;
  zoom?: { value?: number } | number;
  viewBackgroundColor?: string;
  [key: string]: unknown;
};

type ExcalidrawAPI = {
  getSceneElements: () => readonly NotesBoardElement[];
  getAppState: () => ExcalidrawAppState;
  updateScene: (scene: {
    elements?: NotesBoardElement[];
    appState?: Record<string, unknown>;
    commitToHistory?: boolean;
  }) => void;
  setActiveTool?: (tool: { type: string }) => void;
};

type ExcalidrawModule = {
  Excalidraw: React.ComponentType<Record<string, unknown>>;
};

type PendingSceneSave = {
  organizationPublicId: string;
  projectPublicId: string;
  elements: NotesBoardElement[];
  appState?: Record<string, unknown>;
};

export type NotesBoardProps = {
  organizationPublicId: string;
  projectPublicId: string;
  notes: readonly NoteStickySource[];
  canWrite: boolean;
  theme?: "light" | "dark";
  onOpenNote: (noteId: string) => void;
  /**
   * Standalone paper mode (Draw-mode note canvas): initial elements override
   * the sticky reconcile pipeline, note bindings are disabled, and element
   * changes are reported for external persistence instead of localStorage.
   */
  sceneElements?: unknown;
  onChangeElements?: (elements: readonly NotesBoardElement[]) => void;
};

function selectedStickyNoteId(
  elements: readonly NotesBoardElement[],
  selectedElementIds: Record<string, boolean>,
): string | null {
  const selected = elements.filter(
    (element) => !element.isDeleted && selectedElementIds[element.id],
  );
  for (const element of selected) {
    const noteId = noteIdFromSticky(element);
    if (noteId) return noteId;
  }
  return null;
}

export function NotesBoard({
  organizationPublicId,
  projectPublicId,
  notes,
  canWrite,
  theme = "light",
  onOpenNote,
  sceneElements,
  onChangeElements,
}: NotesBoardProps) {
  const paperMode = sceneElements !== undefined;
  const [excalidrawMod, setExcalidrawMod] = useState<ExcalidrawModule | null>(
    null,
  );
  const [loadError, setLoadError] = useState<string | null>(null);
  const [mode, setMode] = useState<NotesBoardInteractionMode>("arrange");
  const modeRef = useRef(mode);
  modeRef.current = mode;

  const apiRef = useRef<ExcalidrawAPI | null>(null);
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingSceneSaveRef = useRef<PendingSceneSave | null>(null);
  const notesRef = useRef(notes);
  notesRef.current = notes;
  const openTrackerRef = useRef<StickyOpenTracker>({ noteId: null, at: 0 });
  const applyingLocksRef = useRef(false);

  const storedScene = useMemo(
    () => (paperMode ? null : loadNotesBoardScene(organizationPublicId, projectPublicId)),
    [organizationPublicId, paperMode, projectPublicId],
  );

  const initialElements = useMemo(() => {
    if (paperMode) {
      const provided = Array.isArray(sceneElements)
        ? (sceneElements as NotesBoardElement[])
        : [];
      return applyStickyInteractionLocks(provided, "draw");
    }
    const base = storedScene?.elements ?? [];
    const reconciled = reconcileSceneWithNotes(base, notes);
    return applyStickyInteractionLocks(reconciled, "arrange");
    // Cold seed per project only; later updates use updateScene.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional cold seed
  }, [organizationPublicId, paperMode, projectPublicId, sceneElements]);

  useEffect(() => {
    let cancelled = false;
    // CSS via package module (host Vite plugin rewrites to inject styles).
    // Never import @excalidraw/excalidraw/index.css — Windows realpath EPERM
    // on package fonts blanks the board.
    void Promise.all([
      import("@excalidraw/excalidraw"),
      import("./excalidraw-css"),
    ])
      .then(([mod]) => {
        if (cancelled) return;
        setExcalidrawMod({
          Excalidraw: mod.Excalidraw as ExcalidrawModule["Excalidraw"],
        });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setLoadError(
          error instanceof Error
            ? error.message
            : "Excalidraw board could not be loaded.",
        );
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const pushElements = useCallback(
    (elements: NotesBoardElement[], commitToHistory = false) => {
      const api = apiRef.current;
      if (!api) return;
      applyingLocksRef.current = true;
      api.updateScene({ elements, commitToHistory });
      // Clear on next frame so onChange from this push is skipped once.
      requestAnimationFrame(() => {
        applyingLocksRef.current = false;
      });
    },
    [],
  );

  const applyModeToScene = useCallback(
    (nextMode: NotesBoardInteractionMode, alsoSetTool: boolean) => {
      const api = apiRef.current;
      if (!api) return;
      const locked = applyStickyInteractionLocks(
        api.getSceneElements() as NotesBoardElement[],
        nextMode,
      );
      if (alsoSetTool) {
        const toolPatch =
          nextMode === "draw"
            ? drawToolAppStatePatch()
            : arrangeToolAppStatePatch();
        api.updateScene({
          elements: locked,
          appState: toolPatch,
          commitToHistory: false,
        });
        // Prefer setActiveTool when available (cleaner than appState patch alone).
        api.setActiveTool?.({
          type: nextMode === "draw" ? "freedraw" : "selection",
        });
      } else {
        pushElements(locked, false);
      }
    },
    [pushElements],
  );

  const setInteractionMode = useCallback(
    (nextMode: NotesBoardInteractionMode) => {
      if (!canWrite) return;
      setMode(nextMode);
      modeRef.current = nextMode;
      applyModeToScene(nextMode, true);
    },
    [applyModeToScene, canWrite],
  );

  // When Tasker notes change, re-reconcile stickies without wiping freehand art.
  useEffect(() => {
    const api = apiRef.current;
    if (!api) return;
    const current = api.getSceneElements() as NotesBoardElement[];
    const reconciled = reconcileSceneWithNotes(current, notes);
    const locked = applyStickyInteractionLocks(reconciled, modeRef.current);
    pushElements(locked, false);
  }, [notes, pushElements]);

  const flushPendingScene = useCallback(() => {
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const pending = pendingSceneSaveRef.current;
    if (!pending) return;
    pendingSceneSaveRef.current = null;
    saveNotesBoardScene(
      pending.organizationPublicId,
      pending.projectPublicId,
      {
        elements: pending.elements,
        appState: pending.appState,
      },
    );
  }, []);

  const persistScene = useCallback(
    (
      elements: readonly NotesBoardElement[],
      appState?: ExcalidrawAppState,
    ) => {
      if (!canWrite) return;
      if (paperMode) {
        // Paper mode: the parent owns persistence (scene API). Still debounced
        // — the scene API is version-guarded, and one PUT per stroke would
        // 409-storm against concurrent sessions.
        if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
        const snapshot: NotesBoardElement[] = [...elements];
        saveTimerRef.current = setTimeout(() => {
          saveTimerRef.current = null;
          onChangeElements?.(snapshot);
        }, SAVE_DEBOUNCE_MS);
        return;
      }
      pendingSceneSaveRef.current = {
        organizationPublicId,
        projectPublicId,
        elements: [...elements] as NotesBoardElement[],
        appState: appState
          ? {
              scrollX: appState.scrollX,
              scrollY: appState.scrollY,
              zoom: appState.zoom,
              viewBackgroundColor: appState.viewBackgroundColor,
            }
          : undefined,
      };
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
      saveTimerRef.current = setTimeout(flushPendingScene, SAVE_DEBOUNCE_MS);
    },
    [
      canWrite,
      flushPendingScene,
      onChangeElements,
      organizationPublicId,
      paperMode,
      projectPublicId,
    ],
  );

  useEffect(() => {
    window.addEventListener("pagehide", flushPendingScene);
    return () => {
      window.removeEventListener("pagehide", flushPendingScene);
      flushPendingScene();
      // Paper mode: flush a pending debounced scene save on unmount too.
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
    };
  }, [flushPendingScene]);

  const handleChange = useCallback(
    (
      elements: readonly NotesBoardElement[],
      appState: ExcalidrawAppState,
    ) => {
      if (applyingLocksRef.current) return;

      // Keep mode aligned with toolbar tool (pen → draw locks; selection → arrange).
      const inferred = modeFromActiveTool(appState.activeTool, modeRef.current);
      if (inferred !== modeRef.current) {
        modeRef.current = inferred;
        setMode(inferred);
        const locked = applyStickyInteractionLocks(elements, inferred);
        pushElements(locked, false);
        persistScene(locked, appState);
        return;
      }

      // Guard: sticky delete of live notes is restored (archive only via sheet).
      const activeIds = new Set(notesRef.current.map((note) => note.id));
      let guarded = elements.map((element) => {
        const noteId = noteIdFromSticky(element);
        if (
          noteId &&
          activeIds.has(noteId) &&
          element.isDeleted &&
          element.type === "rectangle"
        ) {
          return { ...element, isDeleted: false };
        }
        return element;
      });

      // Re-assert sticky lock policy after every scene mutation.
      const locked = applyStickyInteractionLocks(guarded, modeRef.current);
      const locksDiffer =
        locked.length !== elements.length ||
        locked.some((el, i) => el.locked !== elements[i]?.locked || el.isDeleted !== elements[i]?.isDeleted);
      if (locksDiffer) {
        pushElements(locked, false);
        persistScene(locked, appState);
        return;
      }

      persistScene(elements, appState);
    },
    [persistScene, pushElements],
  );

  const handlePointerDown = useCallback(
    (
      activeTool: { type?: string },
      pointerDownState: { origin: { x: number; y: number } },
    ) => {
      if (!canWrite) return;
      if (!shouldTrackStickyOpenPointer(modeRef.current, activeTool)) {
        openTrackerRef.current = { noteId: null, at: 0 };
        return;
      }

      const api = apiRef.current;
      if (!api) return;

      // origin is already scene coordinates — no viewport math required.
      const noteId = hitTestStickyNoteId(
        api.getSceneElements() as NotesBoardElement[],
        pointerDownState.origin,
      );
      const { openNoteId, next } = registerStickyOpenPointer(
        openTrackerRef.current,
        noteId,
        Date.now(),
      );
      openTrackerRef.current = next;
      if (openNoteId) onOpenNote(openNoteId);
    },
    [canWrite, onOpenNote],
  );

  const openSelectedSticky = useCallback(() => {
    const api = apiRef.current;
    if (!api) return;
    const noteId = selectedStickyNoteId(
      api.getSceneElements() as NotesBoardElement[],
      api.getAppState().selectedElementIds,
    );
    if (noteId) onOpenNote(noteId);
  }, [onOpenNote]);

  const renderTopRightUI = useCallback((): ReactNode => {
    if (!canWrite) return null;
    return (
      <div
        className="flex items-center gap-1.5"
        data-lia-notes-board-chrome=""
      >
        <div
          className="flex overflow-hidden rounded-md border border-border bg-background text-xs shadow-sm"
          data-lia-notes-board-mode-toggle=""
          role="group"
          aria-label="Board interaction mode"
        >
          <button
            aria-pressed={mode === "arrange"}
            className={
              mode === "arrange"
                ? "bg-accent px-2 py-1 font-medium text-foreground"
                : "px-2 py-1 text-muted-foreground hover:bg-accent/60"
            }
            data-lia-notes-board-mode="arrange"
            onClick={() => setInteractionMode("arrange")}
            type="button"
          >
            Stickies
          </button>
          <button
            aria-pressed={mode === "draw"}
            className={
              mode === "draw"
                ? "bg-accent px-2 py-1 font-medium text-foreground"
                : "px-2 py-1 text-muted-foreground hover:bg-accent/60"
            }
            data-lia-notes-board-mode="draw"
            onClick={() => setInteractionMode("draw")}
            type="button"
          >
            Draw
          </button>
        </div>
        <button
          className="rounded-md border border-border bg-background px-2 py-1 text-xs font-medium text-foreground shadow-sm hover:bg-accent disabled:opacity-50"
          data-lia-notes-board-open-sticky=""
          onClick={openSelectedSticky}
          type="button"
        >
          Open sticky
        </button>
      </div>
    );
  }, [canWrite, mode, openSelectedSticky, setInteractionMode]);

  if (loadError) {
    return (
      <div
        className="flex h-full min-h-0 items-center justify-center px-6 text-center text-sm text-muted-foreground"
        data-lia-notes-board-error=""
      >
        {loadError}
      </div>
    );
  }

  if (!excalidrawMod) {
    return (
      <div
        aria-live="polite"
        className="flex h-full min-h-0 items-center justify-center px-6 text-sm text-muted-foreground"
        data-lia-notes-board-loading=""
      >
        Loading board…
      </div>
    );
  }

  const { Excalidraw } = excalidrawMod;
  const restoredAppState = storedScene?.appState ?? {};

  return (
    <div
      className="relative h-full min-h-0 w-full overflow-hidden"
      data-lia-notes-board=""
      data-lia-notes-board-interaction={mode}
    >
      <Excalidraw
        excalidrawAPI={(api: ExcalidrawAPI) => {
          apiRef.current = api;
        }}
        initialData={{
          elements: initialElements,
          appState: {
            viewBackgroundColor:
              theme === "dark" ? "#1e1e1e" : "#f4f1ea",
            ...restoredAppState,
            // Cold open in arrange so stickies are movable immediately.
            ...arrangeToolAppStatePatch(),
          },
          scrollToContent: !storedScene,
        }}
        name="Project notes"
        onChange={handleChange}
        onPointerDown={handlePointerDown}
        renderTopRightUI={renderTopRightUI}
        theme={theme}
        UIOptions={{
          canvasActions: {
            loadScene: false,
            saveToActiveFile: false,
            toggleTheme: false,
          },
        }}
        viewModeEnabled={!canWrite}
      />
      {!canWrite ? null : (
        <p
          className="pointer-events-none absolute bottom-2 left-1/2 z-10 -translate-x-1/2 rounded-full bg-background/90 px-3 py-1 text-[11px] text-muted-foreground shadow-sm"
          data-lia-notes-board-hint=""
        >
          {mode === "draw"
            ? "Draw mode — stickies locked so the pen wins. Switch to Stickies to move or open."
            : "Stickies mode — drag paper, double-click to edit. Switch to Draw for freehand."}
        </p>
      )}
    </div>
  );
}

export default NotesBoard;

export { isLiaNoteSticky, noteIdFromSticky, reconcileSceneWithNotes } from "./sticky-element";
export {
  applyStickyInteractionLocks,
  hitTestStickyNoteId,
  modeFromActiveTool,
} from "./board-interaction";
