/**
 * Pointer / mode rules for Notes board stickies vs freehand draw.
 *
 * Stickies live as Excalidraw scene elements so pan/zoom/scroll never need a
 * separate CSS transform sync. Interaction conflict is solved by mode + locks:
 *
 * - draw: sticky rectangles locked → pen/shape tools win the pointer
 * - arrange: sticky rectangles unlocked → select/move stickies; open via hit-test
 *
 * Sticky *text* stays locked in both modes so double-click opens the Tasker sheet
 * instead of Excalidraw's inline text editor.
 */

import {
  isLiaNoteSticky,
  noteIdFromSticky,
  type NotesBoardElement,
} from "./sticky-element";

export type NotesBoardInteractionMode = "draw" | "arrange";

export type ScenePoint = { x: number; y: number };

export type ActiveToolLike = {
  type?: string;
  [key: string]: unknown;
};

/** Tools that own the pointer for freehand / construction (not sticky open). */
const DRAW_TOOL_TYPES = new Set([
  "freedraw",
  "line",
  "arrow",
  "rectangle",
  "diamond",
  "ellipse",
  "image",
  "frame",
  "embeddable",
  "laser",
  "eraser",
]);

export function isDrawTool(activeTool: ActiveToolLike | null | undefined): boolean {
  const type = activeTool?.type;
  return typeof type === "string" && DRAW_TOOL_TYPES.has(type);
}

export function isSelectionTool(
  activeTool: ActiveToolLike | null | undefined,
): boolean {
  return activeTool?.type === "selection";
}

/**
 * Infer board mode from the live Excalidraw tool so toolbar picks stay coherent
 * with sticky locks (user flips to pen → draw mode; selection → arrange).
 */
export function modeFromActiveTool(
  activeTool: ActiveToolLike | null | undefined,
  previous: NotesBoardInteractionMode,
): NotesBoardInteractionMode {
  if (isDrawTool(activeTool)) return "draw";
  if (isSelectionTool(activeTool) || activeTool?.type === "hand") {
    return "arrange";
  }
  return previous;
}

/**
 * Apply lock flags for the current interaction mode.
 * Geometry is unchanged — only `locked` (+ version bump fields if present).
 */
export function applyStickyInteractionLocks(
  elements: readonly NotesBoardElement[],
  mode: NotesBoardInteractionMode,
  now = Date.now(),
): NotesBoardElement[] {
  let changed = false;
  const next = elements.map((element) => {
    if (!isLiaNoteSticky(element) || element.isDeleted) {
      return element;
    }

    // Text always locked → open sheet, never canvas text edit.
    if (element.type === "text") {
      if (element.locked === true) return element;
      changed = true;
      return { ...element, locked: true, updated: now };
    }

    // Rect (paper): locked while drawing, free while arranging.
    const shouldLock = mode === "draw";
    if (element.locked === shouldLock) return element;
    changed = true;
    return { ...element, locked: shouldLock, updated: now };
  });

  return changed ? next : (elements as NotesBoardElement[]);
}

/**
 * Axis-aligned hit test in **scene** coordinates (pointerDownState.origin is scene space).
 * Walks top-most first (array end). Only sticky faces count.
 */
export function hitTestStickyNoteId(
  elements: readonly NotesBoardElement[],
  point: ScenePoint,
): string | null {
  for (let i = elements.length - 1; i >= 0; i -= 1) {
    const element = elements[i];
    if (!element || element.isDeleted) continue;
    if (!isLiaNoteSticky(element)) continue;
    // Prefer the paper rect; text shares the same note id.
    if (element.type !== "rectangle" && element.type !== "text") continue;

    const left = element.x;
    const top = element.y;
    const right = element.x + element.width;
    const bottom = element.y + element.height;
    if (
      point.x >= left &&
      point.x <= right &&
      point.y >= top &&
      point.y <= bottom
    ) {
      return noteIdFromSticky(element);
    }
  }
  return null;
}

/**
 * Whether this pointer-down should count toward sticky open (double-click).
 * Draw tools and hand-pan never open notes.
 */
export function shouldTrackStickyOpenPointer(
  mode: NotesBoardInteractionMode,
  activeTool: ActiveToolLike | null | undefined,
): boolean {
  if (mode !== "arrange") return false;
  if (isDrawTool(activeTool)) return false;
  if (activeTool?.type === "hand") return false;
  // selection or unknown → allow
  return true;
}

export type StickyOpenTracker = {
  noteId: string | null;
  at: number;
};

/**
 * Double-click detector in scene space. Returns note id to open, or null.
 * Pure — caller owns the tracker ref between downs.
 */
export function registerStickyOpenPointer(
  tracker: StickyOpenTracker,
  noteId: string | null,
  now: number,
  windowMs = 350,
): { openNoteId: string | null; next: StickyOpenTracker } {
  if (!noteId) {
    return { openNoteId: null, next: { noteId: null, at: 0 } };
  }
  if (
    tracker.noteId === noteId &&
    tracker.at > 0 &&
    now - tracker.at < windowMs
  ) {
    return { openNoteId: noteId, next: { noteId: null, at: 0 } };
  }
  return { openNoteId: null, next: { noteId, at: now } };
}

/** Prefer selection tool when entering arrange mode (if API available). */
export function arrangeToolAppStatePatch(): Record<string, unknown> {
  return {
    activeTool: {
      type: "selection",
      customType: null,
      locked: false,
      lastActiveTool: null,
    },
  };
}

/** Prefer freedraw when entering draw mode from our chrome (not toolbar). */
export function drawToolAppStatePatch(): Record<string, unknown> {
  return {
    activeTool: {
      type: "freedraw",
      customType: null,
      locked: false,
      lastActiveTool: null,
    },
  };
}
