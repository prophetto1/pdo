import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";

import { useTaskerClient } from "../../adapters/tasker-client-context";
import { projectNotesQueryKey } from "../../project-notes-query-key";

/**
 * Project-scoped Draw-mode scene state for the notes mode switch.
 *
 * The scene is the Draw-mode content of the notes board (owner-locked note
 * definition: the canvas is paper, not a pinboard). It persists server-side
 * per project with optimistic concurrency; localStorage remains an offline
 * cache so the board still paints before the first fetch resolves.
 */

export type NoteSceneSnapshot = {
  version: number;
  /** Serialized Excalidraw elements array (JSON). */
  elements: unknown;
};

const NOTES_SCENE_CACHE_PREFIX = "lia.notesScene.server-sync.v1";

function sceneCacheKey(
  organizationPublicId: string | null | undefined,
  projectPublicId: string | null | undefined,
): string {
  return `${NOTES_SCENE_CACHE_PREFIX}:${organizationPublicId ?? ""}:${projectPublicId ?? ""}`;
}

export function useProjectNoteScene({
  organizationPublicId,
  projectPublicId,
  enabled,
}: {
  organizationPublicId: string | null | undefined;
  projectPublicId: string | null | undefined;
  enabled: boolean;
}) {
  const taskerClient = useTaskerClient({
    organizationPublicId: organizationPublicId ?? null,
    projectPublicId: projectPublicId ?? "",
  });
  const queryClient = useQueryClient();
  const sceneQueryKey = useMemo(
    () => [
      ...projectNotesQueryKey(organizationPublicId, projectPublicId),
      "scene",
    ],
    [organizationPublicId, projectPublicId],
  );

  const sceneQuery = useQuery({
    enabled,
    queryKey: sceneQueryKey,
    queryFn: async (): Promise<NoteSceneSnapshot | null> => {
      const response = await taskerClient.scopedFetch("note-scene");
      if (response.status === 404) return null;
      if (!response.ok) {
        throw new Error(`Scene request failed (${response.status})`);
      }
      const body: unknown = await response.json();
      if (!body) return null;
      const record = body as {
        scene?: unknown;
        version?: unknown;
      };
      const rawScene =
        typeof record.scene === "string"
          ? (JSON.parse(record.scene) as unknown)
          : record.scene;
      const elements = (rawScene as { elements?: unknown })?.elements ?? [];
      // A malformed/missing version must NOT become 0: version 0 means "no
      // scene yet" and would steer the next save into the insert-only path.
      // Without a trustworthy version the save must wait for a refetch.
      if (typeof record.version !== "number" || !Number.isInteger(record.version) || record.version < 0) {
        throw new Error("Scene response carried an invalid version.");
      }
      return {
        version: record.version,
        elements,
      };
    },
  });

  const saveScene = useMutation({
    mutationFn: async ({
      elements,
      expectedVersion,
    }: {
      elements: unknown;
      expectedVersion: number;
    }) => {
      // Offline cache first: the board must survive a refresh even if the
      // request fails.
      try {
        globalThis.localStorage?.setItem(
          sceneCacheKey(organizationPublicId, projectPublicId),
          JSON.stringify({ elements, version: expectedVersion }),
        );
      } catch {
        // Storage may be unavailable; the server copy is authoritative.
      }
      const response = await taskerClient.scopedFetch("note-scene", {
        body: JSON.stringify({
          scene: JSON.stringify({ elements }),
          expectedVersion,
        }),
        headers: { "Content-Type": "application/json" },
        method: "PUT",
      });
      if (response.status === 409) {
        throw new Error("scene-version-conflict");
      }
      if (!response.ok) {
        throw new Error(`Scene save failed (${response.status})`);
      }
      const body = (await response.json()) as { version?: number };
      if (typeof body.version !== "number" || !Number.isInteger(body.version) || body.version < 0) {
        throw new Error("Scene save response carried an invalid version.");
      }
      return body.version;
    },
    onSuccess: (version) => {
      queryClient.setQueryData<NoteSceneSnapshot | null>(
        sceneQueryKey,
        (previous) =>
          previous
            ? { ...previous, version }
            : { version, elements: null },
      );
    },
    // A 409 means another session saved first: the cached version is dead.
    // Invalidate so the query refetches the authoritative version before the
    // next save arms — otherwise every subsequent save repeats the 409.
    onError: (error) => {
      if (error instanceof Error && error.message === "scene-version-conflict") {
        void queryClient.invalidateQueries({ queryKey: sceneQueryKey });
      }
    },
  });

  const loadLocalCache = useCallback(() => {
    try {
      const raw = globalThis.localStorage?.getItem(
        sceneCacheKey(organizationPublicId, projectPublicId),
      );
      if (!raw) return null;
      const parsed = JSON.parse(raw) as { elements?: unknown };
      return parsed.elements ?? null;
    } catch {
      return null;
    }
  }, [organizationPublicId, projectPublicId]);

  return { loadLocalCache, saveScene, sceneQuery };
}
