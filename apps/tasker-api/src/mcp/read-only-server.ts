import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";

import type { TaskerAuthorizationContext } from "../app.js";
import type { ActivityService } from "../activity/routes.js";
import type { ColumnService } from "../column/routes.js";
import type { LabelService } from "../label/routes.js";
import type { NoteService } from "../note/routes.js";
import type { TaskService, TaskView } from "../task/routes.js";
import type { TaskSettingsService } from "../task-settings/routes.js";

export type HostedMcpReadServices = {
  task?: TaskService;
  column?: ColumnService;
  label?: LabelService;
  taskSettings?: TaskSettingsService;
  activity?: ActivityService;
  note?: NoteService;
};

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

function textResult(data: unknown) {
  return {
    content: [
      {
        type: "text" as const,
        text: typeof data === "string" ? data : JSON.stringify(data, null, 2),
      },
    ],
  };
}

function errorResult(message: string) {
  return {
    isError: true as const,
    content: [{ type: "text" as const, text: message }],
  };
}

async function run(fn: () => Promise<unknown>) {
  try {
    return textResult(await fn());
  } catch (error) {
    return errorResult(error instanceof Error ? error.message : String(error));
  }
}

/**
 * Hosted MCP tool surface.
 * TAC-7: read tools. TAC-8: write tools for owner/editor (same gates as REST).
 */
export function createHostedReadOnlyMcpServer(
  authorization: TaskerAuthorizationContext,
  services: HostedMcpReadServices,
): McpServer {
  const server = new McpServer({
    name: "lia-tasker",
    version: "0.1.0",
  });

  server.registerTool(
    "whoami",
    {
      description:
        "Return the Tasker authorization scope for the current MCP bearer (org/project/role).",
      inputSchema: z.object({}),
    },
    async () =>
      run(async () => ({
        userId: authorization.userId,
        organizationPublicId: authorization.organizationPublicId,
        projectPublicId: authorization.projectPublicId,
        membershipRole: authorization.membershipRole,
        transport: "hosted-http",
        mode: canWrite(authorization) ? "read-write" : "read-only",
      })),
  );

  if (services.task) {
    const taskService = services.task;
    server.registerTool(
      "list_board_summary",
      {
        description:
          "Compact board inventory: status counts + task id/number/title/status/priority without descriptions.",
        inputSchema: z.object({}),
      },
      async () =>
        run(async () => {
          const board = await taskService.listProjectTasks(authorization, {});
          const flat: TaskView[] = [];
          for (const column of board.data.columns ?? []) {
            for (const task of column.tasks ?? []) flat.push(task);
          }
          for (const task of board.data.archivedTasks ?? []) flat.push(task);
          for (const task of board.data.plannedTasks ?? []) flat.push(task);
          const tasks = flat.map((task) => ({
            id: task.id,
            number: task.number,
            title: task.title,
            status: task.status,
            priority: task.priority,
            parentTaskId: task.parentTaskId ?? null,
          }));
          const byStatus: Record<string, number> = {};
          for (const task of tasks) {
            const key = String(task.status ?? "unknown");
            byStatus[key] = (byStatus[key] ?? 0) + 1;
          }
          return {
            projectId: authorization.projectPublicId,
            name: board.data.name,
            slug: board.data.slug,
            byStatus,
            tasks,
          };
        }),
    );

    server.registerTool(
      "get_task",
      {
        description: "Get a task by id.",
        inputSchema: z.object({
          taskId: z.string().trim().min(1),
        }),
      },
      async ({ taskId }) =>
        run(() => taskService.getTask(authorization, taskId)),
    );

    server.registerTool(
      "find_task_by_number",
      {
        description:
          "Resolve a board task by human number and return the full task record.",
        inputSchema: z.object({
          number: z.number().int().positive(),
        }),
      },
      async ({ number }) =>
        run(async () => {
          const board = await taskService.listProjectTasks(authorization, {});
          const flat: TaskView[] = [];
          for (const column of board.data.columns ?? []) {
            for (const task of column.tasks ?? []) flat.push(task);
          }
          const match = flat.find((task) => task.number === number);
          if (!match?.id) {
            throw new Error(
              `No task with number ${number} on this project board`,
            );
          }
          return taskService.getTask(authorization, match.id);
        }),
    );
  }

  if (services.column) {
    const columnService = services.column;
    server.registerTool(
      "list_columns",
      {
        description: "List workflow columns for the current project.",
        inputSchema: z.object({}),
      },
      async () => run(() => columnService.listColumns(authorization)),
    );
  }

  if (services.label) {
    const labelService = services.label;
    server.registerTool(
      "list_project_labels",
      {
        description:
          "List project-level Tasker labels (not task-assigned instances).",
        inputSchema: z.object({}),
      },
      async () => run(() => labelService.listProjectLabels(authorization)),
    );
  }

  if (services.taskSettings) {
    const taskSettingsService = services.taskSettings;
    server.registerTool(
      "get_task_settings",
      {
        description: "Get Tasker project settings (e.g. task key).",
        inputSchema: z.object({}),
      },
      async () => run(() => taskSettingsService.getSettings(authorization)),
    );
  }

  if (services.activity) {
    const activityService = services.activity;
    server.registerTool(
      "list_task_activity",
      {
        description: "List activity/comments for a task.",
        inputSchema: z.object({
          taskId: z.string().trim().min(1),
        }),
      },
      async ({ taskId }) =>
        run(() => activityService.listActivities(authorization, taskId)),
    );
  }

  if (services.note) {
    const noteService = services.note;
    server.registerTool(
      "list_notes",
      {
        description:
          "List active notes on the current project (newest first).",
        inputSchema: z.object({}),
      },
      async () => run(() => noteService.listNotes(authorization)),
    );
    server.registerTool(
      "get_note",
      {
        description: "Get a note by id.",
        inputSchema: z.object({
          noteId: z.string().trim().min(1),
        }),
      },
      async ({ noteId }) =>
        run(() => noteService.getNote(authorization, noteId)),
    );
  }

  // --- Write tools (TAC-8): owner/editor only, same rules as REST ---
  if (canWrite(authorization) && services.task) {
    const taskService = services.task;
    server.registerTool(
      "create_task",
      {
        description: "Create a task on the current project board.",
        inputSchema: z.object({
          title: z.string().trim().min(1),
          description: z.string().optional(),
          status: z.string().trim().min(1),
          priority: z
            .enum(["no-priority", "low", "medium", "high", "urgent"])
            .default("no-priority"),
        }),
      },
      async (args) =>
        run(() =>
          taskService.createTask(authorization, {
            title: args.title,
            description: args.description ?? "",
            status: args.status,
            priority: args.priority,
          }),
        ),
    );
    server.registerTool(
      "update_task_status",
      {
        description: "Move a task to a status/column.",
        inputSchema: z.object({
          taskId: z.string().trim().min(1),
          status: z.string().trim().min(1),
        }),
      },
      async ({ taskId, status }) =>
        run(() =>
          taskService.updateTaskStatus(authorization, taskId, { status }),
        ),
    );
    server.registerTool(
      "update_task_title",
      {
        description: "Update a task title.",
        inputSchema: z.object({
          taskId: z.string().trim().min(1),
          title: z.string().trim().min(1),
        }),
      },
      async ({ taskId, title }) =>
        run(() =>
          taskService.updateTaskTitle(authorization, taskId, { title }),
        ),
    );
  }

  if (canWrite(authorization) && services.activity) {
    const activityService = services.activity;
    server.registerTool(
      "create_task_comment",
      {
        description: "Add a comment on a task.",
        inputSchema: z.object({
          taskId: z.string().trim().min(1),
          comment: z.string().trim().min(1),
        }),
      },
      async ({ taskId, comment }) =>
        run(() =>
          activityService.createComment(authorization, { taskId, comment }),
        ),
    );
  }

  if (canWrite(authorization) && services.note) {
    const noteService = services.note;
    server.registerTool(
      "create_note",
      {
        description: "Create a note on the current project.",
        inputSchema: z.object({
          title: z.string().optional(),
          description: z.string().optional(),
        }),
      },
      async (args) =>
        run(() =>
          noteService.createNote(authorization, {
            title: args.title,
            description: args.description,
          }),
        ),
    );
    server.registerTool(
      "update_note",
      {
        description: "Update a note's title and/or markdown description.",
        inputSchema: z.object({
          noteId: z.string().trim().min(1),
          title: z.string().optional(),
          description: z.string().optional(),
        }),
      },
      async ({ noteId, title, description }) =>
        run(() =>
          noteService.updateNote(authorization, noteId, {
            title,
            description,
          }),
        ),
    );
    server.registerTool(
      "archive_note",
      {
        description: "Archive (soft-delete) a note.",
        inputSchema: z.object({
          noteId: z.string().trim().min(1),
        }),
      },
      async ({ noteId }) =>
        run(() => noteService.archiveNote(authorization, noteId)),
    );
  }

  return server;
}
