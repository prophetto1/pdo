/**
 * Per-project Notes board scene persistence (v1: localStorage).
 * Shared multi-device persistence is v2 (Tasker board blob) — see design spec.
 */

import type { NotesBoardElement } from "./sticky-element";

export const NOTES_BOARD_STORAGE_PREFIX = "lia.notesBoard.v1";

export type NotesBoardSceneSnapshot = {
  version: 1;
  elements: NotesBoardElement[];
  appState?: Record<string, unknown>;
  updatedAt: string;
};

export function notesBoardStorageKey(
  organizationPublicId: string,
  projectPublicId: string,
): string {
  return `${NOTES_BOARD_STORAGE_PREFIX}:${organizationPublicId}:${projectPublicId}`;
}

export function loadNotesBoardScene(
  organizationPublicId: string,
  projectPublicId: string,
  storage: Pick<Storage, "getItem"> = globalThis.localStorage,
): NotesBoardSceneSnapshot | null {
  if (!organizationPublicId || !projectPublicId) return null;
  try {
    const raw = storage.getItem(
      notesBoardStorageKey(organizationPublicId, projectPublicId),
    );
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const record = parsed as Record<string, unknown>;
    if (record.version !== 1 || !Array.isArray(record.elements)) return null;
    return {
      version: 1,
      elements: record.elements as NotesBoardElement[],
      appState:
        record.appState && typeof record.appState === "object"
          ? (record.appState as Record<string, unknown>)
          : undefined,
      updatedAt:
        typeof record.updatedAt === "string"
          ? record.updatedAt
          : new Date(0).toISOString(),
    };
  } catch {
    return null;
  }
}

export function saveNotesBoardScene(
  organizationPublicId: string,
  projectPublicId: string,
  snapshot: Omit<NotesBoardSceneSnapshot, "version" | "updatedAt"> & {
    updatedAt?: string;
  },
  storage: Pick<Storage, "setItem"> = globalThis.localStorage,
): void {
  if (!organizationPublicId || !projectPublicId) return;
  const payload: NotesBoardSceneSnapshot = {
    version: 1,
    elements: snapshot.elements,
    appState: snapshot.appState,
    updatedAt: snapshot.updatedAt ?? new Date().toISOString(),
  };
  storage.setItem(
    notesBoardStorageKey(organizationPublicId, projectPublicId),
    JSON.stringify(payload),
  );
}
