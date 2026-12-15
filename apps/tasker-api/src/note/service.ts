import { and, asc, desc, eq, isNull } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { noteTable } from "../database/schema.js";
import { withProjectWriteTransaction } from "../project-transaction-lock.js";
import type { CreateNoteInput, NoteView, UpdateNoteInput } from "./routes.js";

const selectedNoteFields = {
  id: noteTable.id,
  title: noteTable.title,
  description: noteTable.description,
  archivedAt: noteTable.archivedAt,
  createdByUserId: noteTable.createdByUserId,
  createdAt: noteTable.createdAt,
  updatedAt: noteTable.updatedAt,
};

type SelectedNote = {
  id: string;
  title: string;
  description: string;
  archivedAt: Date | null;
  createdByUserId: string;
  createdAt: Date;
  updatedAt: Date;
};

const noteView = (note: SelectedNote): NoteView => ({
  ...note,
  archivedAt: note.archivedAt ? note.archivedAt.toISOString() : null,
  createdAt: note.createdAt.toISOString(),
  updatedAt: note.updatedAt.toISOString(),
});

export class DrizzleNoteService {
  constructor(private readonly database: TaskerDatabase) {}

  async listNotes(
    context: TaskerAuthorizationContext,
    options: { includeArchived?: boolean } = {},
  ): Promise<NoteView[]> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const membership = eq(
      noteTable.projectId,
      context.projectInternalId,
    );
    const scope = options.includeArchived
      ? membership
      : and(membership, isNull(noteTable.archivedAt));
    const notes = await this.database
      .select(selectedNoteFields)
      .from(noteTable)
      .where(scope)
      .orderBy(desc(noteTable.createdAt), asc(noteTable.id));
    return notes.map(noteView);
  }

  async getNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const [note] = await this.database
      .select(selectedNoteFields)
      .from(noteTable)
      .where(
        and(
          eq(noteTable.id, noteId),
          eq(noteTable.projectId, context.projectInternalId),
          isNull(noteTable.archivedAt),
        ),
      )
      .limit(1);
    if (!note) throw new HTTPException(404, { message: "Note not found" });
    return noteView(note);
  }

  async createNote(
    context: TaskerAuthorizationContext,
    input: CreateNoteInput,
  ): Promise<NoteView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [inserted] = await database
          .insert(noteTable)
          .values({
            projectId: liveContext.projectInternalId,
            createdByUserId: liveContext.userId,
            title: input.title ?? "",
            description: input.description ?? "",
          })
          .returning(selectedNoteFields);
        if (!inserted) {
          throw new HTTPException(500, { message: "Failed to create note" });
        }
        return noteView(inserted);
      },
    );
  }

  async updateNote(
    context: TaskerAuthorizationContext,
    noteId: string,
    input: UpdateNoteInput,
  ): Promise<NoteView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    const set: Partial<{ title: string; description: string }> = {};
    if (input.title !== undefined) set.title = input.title;
    if (input.description !== undefined) set.description = input.description;
    if (Object.keys(set).length === 0) return this.getNote(context, noteId);

    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [updated] = await database
          .update(noteTable)
          .set(set)
          .where(
            and(
              eq(noteTable.id, noteId),
              eq(noteTable.projectId, liveContext.projectInternalId),
              isNull(noteTable.archivedAt),
            ),
          )
          .returning(selectedNoteFields);
        if (!updated) {
          throw new HTTPException(404, { message: "Note not found" });
        }
        return noteView(updated);
      },
    );
  }

  async archiveNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [archived] = await database
          .update(noteTable)
          .set({ archivedAt: new Date() })
          .where(
            and(
              eq(noteTable.id, noteId),
              eq(noteTable.projectId, liveContext.projectInternalId),
              isNull(noteTable.archivedAt),
            ),
          )
          .returning(selectedNoteFields);
        if (!archived) {
          throw new HTTPException(404, { message: "Note not found" });
        }
        return noteView(archived);
      },
    );
  }

  async restoreNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [restored] = await database
          .update(noteTable)
          .set({ archivedAt: null })
          .where(
            and(
              eq(noteTable.id, noteId),
              eq(noteTable.projectId, liveContext.projectInternalId),
            ),
          )
          .returning(selectedNoteFields);
        if (!restored) {
          throw new HTTPException(404, { message: "Note not found" });
        }
        return noteView(restored);
      },
    );
  }
}
