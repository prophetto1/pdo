/**
 * Sticky note elements for the Notes Excalidraw board.
 * Stickies are stock Excalidraw elements stamped with customData that binds
 * them to Tasker /api/note rows. Full markdown body stays in the note sheet.
 */

export const LIA_NOTE_STICKY_KIND = "project-note-sticky" as const;

export type LiaNoteStickyCustomData = {
  liaKind: typeof LIA_NOTE_STICKY_KIND;
  liaNoteId: string;
};

export type NoteStickySource = {
  id: string;
  title: string;
  description: string;
};

/** Minimal scene element shape we read/write (compatible with Excalidraw). */
export type NotesBoardElement = {
  id: string;
  type: string;
  x: number;
  y: number;
  width: number;
  height: number;
  angle: number;
  strokeColor: string;
  backgroundColor: string;
  fillStyle: string;
  strokeWidth: number;
  strokeStyle: string;
  roughness: number;
  opacity: number;
  groupIds: string[];
  frameId: string | null;
  roundness: { type: number } | null;
  seed: number;
  versionNonce: number;
  isDeleted: boolean;
  boundElements: { id: string; type: string }[] | null;
  updated: number;
  link: string | null;
  locked: boolean;
  customData?: Record<string, unknown> | null;
  // text
  text?: string;
  fontSize?: number;
  fontFamily?: number;
  textAlign?: string;
  verticalAlign?: string;
  containerId?: string | null;
  originalText?: string;
  autoResize?: boolean;
  lineHeight?: number;
  // generic catch-all for library fields we pass through
  [key: string]: unknown;
};

export const STICKY_DEFAULT_WIDTH = 200;
export const STICKY_DEFAULT_HEIGHT = 180;
export const STICKY_YELLOW = "#fff3a3";
export const STICKY_STROKE = "#c4a000";
export const STICKY_INK = "#1a1a1a";

const STICKY_COLS = 4;
const STICKY_GAP_X = 24;
const STICKY_GAP_Y = 24;
const STICKY_ORIGIN_X = 80;
const STICKY_ORIGIN_Y = 80;

function plainSnippet(description: string, max = 120): string {
  const text = description
    .replace(/[#*_>~`[\]()]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

export function stickyFaceText(note: NoteStickySource): string {
  const title = note.title.trim() || "Untitled";
  const snippet = plainSnippet(note.description);
  return snippet ? `${title}\n\n${snippet}` : title;
}

export function isLiaNoteSticky(
  element: NotesBoardElement | null | undefined,
): element is NotesBoardElement & { customData: LiaNoteStickyCustomData } {
  if (!element || element.isDeleted) return false;
  const data = element.customData;
  if (!data || typeof data !== "object") return false;
  return (
    data.liaKind === LIA_NOTE_STICKY_KIND &&
    typeof data.liaNoteId === "string" &&
    data.liaNoteId.length > 0
  );
}

export function noteIdFromSticky(
  element: NotesBoardElement | null | undefined,
): string | null {
  if (!isLiaNoteSticky(element)) return null;
  return element.customData.liaNoteId;
}

/** Read the durable note binding during reconciliation, including soft-deleted elements. */
function boundNoteId(
  element: NotesBoardElement | null | undefined,
): string | null {
  if (!element) return null;
  const data = element.customData;
  if (!data || typeof data !== "object") return null;
  return data.liaKind === LIA_NOTE_STICKY_KIND &&
    typeof data.liaNoteId === "string" &&
    data.liaNoteId.length > 0
    ? data.liaNoteId
    : null;
}

export function layoutPositionForIndex(index: number): { x: number; y: number } {
  const col = index % STICKY_COLS;
  const row = Math.floor(index / STICKY_COLS);
  return {
    x: STICKY_ORIGIN_X + col * (STICKY_DEFAULT_WIDTH + STICKY_GAP_X),
    y: STICKY_ORIGIN_Y + row * (STICKY_DEFAULT_HEIGHT + STICKY_GAP_Y),
  };
}

function randomSeed(): number {
  return Math.floor(Math.random() * 2 ** 31);
}

/**
 * Build a yellow rectangle sticky bound to a note.
 * Text is drawn on the rect via Excalidraw text-in-container pattern when the
 * host converts; for pure reconcile we use a single rectangle + label text
 * group with shared groupIds.
 */
export function buildStickyElements(
  note: NoteStickySource,
  position: { x: number; y: number },
  now = Date.now(),
): NotesBoardElement[] {
  const groupId = `lia-note-group-${note.id}`;
  const rectId = `lia-note-rect-${note.id}`;
  const textId = `lia-note-text-${note.id}`;
  const face = stickyFaceText(note);
  const customData: LiaNoteStickyCustomData = {
    liaKind: LIA_NOTE_STICKY_KIND,
    liaNoteId: note.id,
  };

  const rect: NotesBoardElement = {
    id: rectId,
    type: "rectangle",
    x: position.x,
    y: position.y,
    width: STICKY_DEFAULT_WIDTH,
    height: STICKY_DEFAULT_HEIGHT,
    angle: 0,
    strokeColor: STICKY_STROKE,
    backgroundColor: STICKY_YELLOW,
    fillStyle: "solid",
    strokeWidth: 1,
    strokeStyle: "solid",
    roughness: 0,
    opacity: 100,
    groupIds: [groupId],
    frameId: null,
    roundness: { type: 3 },
    seed: randomSeed(),
    versionNonce: randomSeed(),
    isDeleted: false,
    boundElements: [{ id: textId, type: "text" }],
    updated: now,
    link: null,
    // Unlocked by default (arrange). Draw mode applies locks via board-interaction.
    locked: false,
    customData: { ...customData },
  };

  const text: NotesBoardElement = {
    id: textId,
    type: "text",
    x: position.x + 12,
    y: position.y + 12,
    width: STICKY_DEFAULT_WIDTH - 24,
    height: STICKY_DEFAULT_HEIGHT - 24,
    angle: 0,
    strokeColor: STICKY_INK,
    backgroundColor: "transparent",
    fillStyle: "solid",
    strokeWidth: 1,
    strokeStyle: "solid",
    roughness: 0,
    opacity: 100,
    groupIds: [groupId],
    frameId: null,
    roundness: null,
    seed: randomSeed(),
    versionNonce: randomSeed(),
    isDeleted: false,
    boundElements: null,
    updated: now,
    link: null,
    // Always locked: markdown body edits in Tasker sheet, not canvas text tool.
    locked: true,
    customData: { ...customData },
    text: face,
    originalText: face,
    fontSize: 16,
    fontFamily: 1,
    textAlign: "left",
    verticalAlign: "top",
    containerId: rectId,
    autoResize: true,
    lineHeight: 1.25,
  };

  return [rect, text];
}

/**
 * Merge Tasker notes into an Excalidraw element list.
 * - Adds stickies for notes that lack a sticky
 * - Soft-deletes stickies whose note is gone
 * - Refreshes sticky face text from current note title/snippet (keeps geometry)
 */
export function reconcileSceneWithNotes(
  elements: readonly NotesBoardElement[],
  notes: readonly NoteStickySource[],
  now = Date.now(),
): NotesBoardElement[] {
  const notesById = new Map(notes.map((note) => [note.id, note]));
  const presentNoteIds = new Set<string>();

  // A previously unresolved notes query could soft-delete the saved pair and
  // append a replacement with the same binding. Prefer the deleted original:
  // it owns the user's last geometry. Later duplicates remain soft-deleted.
  const canonicalElementIndex = new Map<string, number>();
  elements.forEach((element, index) => {
    const noteId = boundNoteId(element);
    if (!noteId || !notesById.has(noteId)) return;
    const binding = `${noteId}:${element.type}`;
    const currentIndex = canonicalElementIndex.get(binding);
    if (currentIndex === undefined) {
      canonicalElementIndex.set(binding, index);
      return;
    }
    const current = elements[currentIndex];
    if (element.isDeleted && current && !current.isDeleted) {
      canonicalElementIndex.set(binding, index);
    }
  });

  const next: NotesBoardElement[] = elements.map((element, index) => {
    const noteId = boundNoteId(element);
    if (!noteId) return { ...element };

    const note = notesById.get(noteId);
    if (!note) {
      return element.isDeleted
        ? { ...element }
        : { ...element, isDeleted: true, updated: now };
    }

    const binding = `${noteId}:${element.type}`;
    if (canonicalElementIndex.get(binding) !== index) {
      return element.isDeleted
        ? { ...element }
        : { ...element, isDeleted: true, updated: now };
    }

    presentNoteIds.add(noteId);

    const restored = element.isDeleted
      ? { ...element, isDeleted: false, updated: now }
      : { ...element };

    if (element.type === "text") {
      const face = stickyFaceText(note);
      if (restored.text === face && restored.originalText === face) {
        return restored;
      }
      return {
        ...restored,
        text: face,
        originalText: face,
        updated: now,
      };
    }

    return restored;
  });

  let layoutIndex = presentNoteIds.size;
  for (const note of notes) {
    if (presentNoteIds.has(note.id)) continue;
    // Prefer packing new stickies after existing auto-grid slots.
    const position = layoutPositionForIndex(layoutIndex);
    layoutIndex += 1;
    next.push(...buildStickyElements(note, position, now));
    presentNoteIds.add(note.id);
  }

  return next;
}

/** Collect unique note ids represented by non-deleted stickies. */
export function stickyNoteIds(
  elements: readonly NotesBoardElement[],
): string[] {
  const ids = new Set<string>();
  for (const element of elements) {
    if (element.isDeleted) continue;
    const noteId = noteIdFromSticky(element);
    if (noteId) ids.add(noteId);
  }
  return [...ids];
}
