import { and, eq } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { noteSceneTable } from "../database/schema.js";
import { withProjectWriteTransaction } from "../project-transaction-lock.js";
import type { NoteSceneView } from "./routes.js";

type SceneRow = {
  projectId: string;
  scene: string;
  version: number;
  updatedAt: Date;
};

const sceneView = (scene: {
  projectId: string;
  scene: unknown;
  version: number;
  updatedAt: Date;
}): NoteSceneView => ({
  projectId: scene.projectId,
  // The route layer validates the payload is a JSON string before it reaches
  // the service; jsonb round-trips as the JSON value we stored.
  scene:
    typeof scene.scene === "string"
      ? scene.scene
      : JSON.stringify(scene.scene),
  version: scene.version,
  updatedAt: scene.updatedAt.toISOString(),
});

export class DrizzleNoteSceneService {
  constructor(private readonly database: TaskerDatabase) {}

  async getScene(
    context: TaskerAuthorizationContext,
  ): Promise<NoteSceneView | null> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const [scene] = await this.database
      .select({
        projectId: noteSceneTable.projectId,
        scene: noteSceneTable.scene,
        version: noteSceneTable.version,
        updatedAt: noteSceneTable.updatedAt,
      })
      .from(noteSceneTable)
      .where(eq(noteSceneTable.projectId, context.projectInternalId))
      .limit(1);
    return scene ? sceneView(scene) : null;
  }

  async putScene(
    context: TaskerAuthorizationContext,
    input: { scene: string; expectedVersion: number },
  ): Promise<NoteSceneView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        // Optimistic concurrency: the version precondition and the write happen
        // in the same transaction, so two concurrent savers cannot clobber.
        if (input.expectedVersion === 0) {
          // Client observed "no scene". Insert-only: if a row already exists
          // (another session created it meanwhile), refuse with 409 so the
          // client refetches instead of silently overwriting it.
          const [created] = await database
            .insert(noteSceneTable)
            .values({
              projectId: liveContext.projectInternalId,
              scene: input.scene,
              version: 1,
              updatedByUserId: context.userId,
            })
            .onConflictDoNothing({ target: noteSceneTable.projectId })
            .returning();
          if (!created) {
            throw new HTTPException(409, {
              message: "scene-version-conflict",
            });
          }
          return sceneView(created);
        }

        const [updated] = await database
          .update(noteSceneTable)
          .set({
            scene: input.scene,
            version: input.expectedVersion + 1,
            updatedByUserId: context.userId,
            updatedAt: new Date(),
          })
          .where(
            and(
              eq(noteSceneTable.projectId, liveContext.projectInternalId),
              eq(noteSceneTable.version, input.expectedVersion),
            ),
          )
          .returning();
        if (!updated) {
          throw new HTTPException(409, {
            message: "scene-version-conflict",
          });
        }
        return sceneView(updated);
      },
    );
  }
}
