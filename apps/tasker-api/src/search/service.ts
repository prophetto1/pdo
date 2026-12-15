import {
  and,
  desc,
  eq,
  ilike,
  ne,
  or,
  sql,
} from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  activityTable,
  liaUserTable,
  projectSettingsTable,
  taskTable,
} from "../database/schema.js";
import type {
  TaskerSearchResponse,
  TaskerSearchResult,
  TaskerSearchType,
} from "./routes.js";

const escapeLike = (value: string) => value.replace(/[\\%_]/g, "\\$&");

const toDisplayCase = (value: string) =>
  value
    .replace(/[-_]/g, " ")
    .split(" ")
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");

const eventText = (
  eventData: Record<string, unknown>,
  key: string,
  fallback = "",
) => {
  const value = eventData[key];
  return value === null || value === undefined ? fallback : String(value);
};

const POSTGRES_INTEGER_MAX = 2_147_483_647;

const parseExactTaskNumber = (value: string | undefined): number | null => {
  if (!value) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed >= 1 && parsed <= POSTGRES_INTEGER_MAX
    ? parsed
    : null;
};

export const getActivitySearchContent = (
  type: string,
  content: string | null,
  eventData: unknown,
): string | undefined => {
  if (content) return content;
  const data =
    eventData && typeof eventData === "object" && !Array.isArray(eventData)
      ? (eventData as Record<string, unknown>)
      : {};

  switch (type) {
    case "status_changed":
      return `changed status from ${toDisplayCase(eventText(data, "oldStatus"))} to ${toDisplayCase(eventText(data, "newStatus"))}`;
    case "priority_changed":
      return `changed priority from ${toDisplayCase(eventText(data, "oldPriority"))} to ${toDisplayCase(eventText(data, "newPriority"))}`;
    case "unassigned":
      return "unassigned the task";
    case "assignee_changed":
      return data.isSelfAssigned === true || data.isSelfAssigned === "true"
        ? "assigned the task to themselves"
        : `assigned the task to ${eventText(data, "newAssignee", "someone")}`;
    case "due_date_changed": {
      const oldDueDate = eventText(data, "oldDueDate");
      const newDueDate = eventText(data, "newDueDate");
      if (!newDueDate) return "cleared the due date";
      return oldDueDate
        ? `changed due date from ${oldDueDate} to ${newDueDate}`
        : `set due date to ${newDueDate}`;
    }
    case "start_date_changed": {
      const oldStartDate = eventText(data, "oldStartDate");
      const newStartDate = eventText(data, "newStartDate");
      if (!newStartDate) return "cleared the start date";
      return oldStartDate
        ? `changed start date from ${oldStartDate} to ${newStartDate}`
        : `set start date to ${newStartDate}`;
    }
    case "title_changed":
      return `changed title from "${eventText(data, "oldTitle")}" to "${eventText(data, "newTitle")}"`;
    case "description_changed":
      return "changed the description";
    case "position_changed":
      return "changed the task position";
    case "label_assigned":
      return `assigned label ${eventText(data, "labelName", "to the task")}`;
    case "label_unassigned":
      return `removed label ${eventText(data, "labelName", "from the task")}`;
    case "moved": {
      const fromProject = eventText(data, "fromProjectName");
      const toProject = eventText(data, "toProjectName");
      return fromProject && toProject
        ? `moved the task from ${fromProject} to ${toProject}`
        : "moved the task";
    }
    case "task":
    case "created":
      return "created the task";
    default:
      return undefined;
  }
};

export class DrizzleTaskerSearchService {
  constructor(private readonly database: TaskerDatabase) {}

  async search(
    context: TaskerAuthorizationContext,
    input: { query: string; type: TaskerSearchType; limit: number },
  ): Promise<TaskerSearchResponse> {
    const query = input.query.trim();
    if (query.length < 2 || query.length > 200) {
      throw new HTTPException(400, {
        message: "Search query must contain from 2 through 200 characters",
      });
    }
    if (!Number.isInteger(input.limit) || input.limit < 1 || input.limit > 50) {
      throw new HTTPException(400, { message: "Invalid search limit" });
    }
    await assertCurrentProjectMembership(this.database, context, "read");

    const [settings] = await this.database
      .select({ taskKey: projectSettingsTable.taskKey })
      .from(projectSettingsTable)
      .where(eq(projectSettingsTable.projectId, context.projectInternalId))
      .limit(1);
    const taskKey = settings?.taskKey ?? context.projectPublicId.slice(0, 8).toUpperCase();
    const exactTaskNumberMatch = new RegExp(
      `^${taskKey.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}-(\\d+)$`,
      "i",
    ).exec(query);
    const exactTaskNumber = parseExactTaskNumber(exactTaskNumberMatch?.[1]);
    const pattern = `%${escapeLike(query)}%`;
    const prefixPattern = `${escapeLike(query)}%`;
    const taskMatch = or(
      ilike(taskTable.title, pattern),
      ilike(taskTable.description, pattern),
      ...(exactTaskNumber !== null
        ? [eq(taskTable.number, exactTaskNumber)]
        : []),
    );
    const taskRelevanceScore = sql<number>`case
      when ${exactTaskNumber !== null} and ${taskTable.number} = ${exactTaskNumber ?? -1} then 100
      when ${taskTable.title} ilike ${prefixPattern} escape '\\' then 80
      when ${taskTable.title} ilike ${pattern} escape '\\' then 60
      else 40 end`;

    const includeTasks = input.type === "all" || input.type === "tasks";
    const includeComments = input.type === "all" || input.type === "comments";
    const includeActivities =
      input.type === "all" || input.type === "activities";
    const taskResults: TaskerSearchResult[] = [];
    const activityResults: TaskerSearchResult[] = [];
    let taskCount = 0;
    let activityCount = 0;

    if (includeTasks) {
      const taskScope = and(
        eq(taskTable.projectId, context.projectInternalId),
        taskMatch,
      );
      const [tasks, [{ count }]] = await Promise.all([
        this.database
          .select({
            id: taskTable.id,
            title: taskTable.title,
            description: taskTable.description,
            number: taskTable.number,
            priority: taskTable.priority,
            status: taskTable.status,
            createdAt: taskTable.createdAt,
            relevanceScore: taskRelevanceScore,
          })
          .from(taskTable)
          .where(taskScope)
          .orderBy(
            desc(taskRelevanceScore),
            desc(taskTable.createdAt),
            desc(taskTable.id),
          )
          .limit(input.limit),
        this.database
          .select({ count: sql<number>`count(*)` })
          .from(taskTable)
          .where(taskScope),
      ]);
      taskCount = Number(count ?? 0);
      taskResults.push(
        ...tasks.map((task) => ({
          id: task.id,
          type: "task" as const,
          title: task.title,
          ...(task.description ? { description: task.description } : {}),
          taskId: task.id,
          taskNumber: Number(task.number ?? 0),
          taskKey,
          ...(task.priority ? { priority: task.priority } : {}),
          status: task.status,
          createdAt: task.createdAt.toISOString(),
          relevanceScore: Number(task.relevanceScore),
        })),
      );
    }

    if (includeComments || includeActivities) {
      const activityKind =
        includeComments && includeActivities
          ? undefined
          : includeComments
            ? eq(activityTable.type, "comment")
            : ne(activityTable.type, "comment");
      const renderedActivityText = sql<string>`case
        when nullif(${activityTable.content}, '') is not null then ${activityTable.content}
        when ${activityTable.type} = 'status_changed' then concat('changed status from ', initcap(replace(replace(coalesce(${activityTable.eventData}->>'oldStatus', ''), '-', ' '), '_', ' ')), ' to ', initcap(replace(replace(coalesce(${activityTable.eventData}->>'newStatus', ''), '-', ' '), '_', ' ')))
        when ${activityTable.type} = 'priority_changed' then concat('changed priority from ', initcap(replace(replace(coalesce(${activityTable.eventData}->>'oldPriority', ''), '-', ' '), '_', ' ')), ' to ', initcap(replace(replace(coalesce(${activityTable.eventData}->>'newPriority', ''), '-', ' '), '_', ' ')))
        when ${activityTable.type} = 'unassigned' then 'unassigned the task'
        when ${activityTable.type} = 'assignee_changed' and ${activityTable.eventData}->>'isSelfAssigned' = 'true' then 'assigned the task to themselves'
        when ${activityTable.type} = 'assignee_changed' then concat('assigned the task to ', coalesce(${activityTable.eventData}->>'newAssignee', 'someone'))
        when ${activityTable.type} = 'due_date_changed' and nullif(${activityTable.eventData}->>'newDueDate', '') is null then 'cleared the due date'
        when ${activityTable.type} = 'due_date_changed' and nullif(${activityTable.eventData}->>'oldDueDate', '') is null then concat('set due date to ', ${activityTable.eventData}->>'newDueDate')
        when ${activityTable.type} = 'due_date_changed' then concat('changed due date from ', ${activityTable.eventData}->>'oldDueDate', ' to ', ${activityTable.eventData}->>'newDueDate')
        when ${activityTable.type} = 'start_date_changed' and nullif(${activityTable.eventData}->>'newStartDate', '') is null then 'cleared the start date'
        when ${activityTable.type} = 'start_date_changed' and nullif(${activityTable.eventData}->>'oldStartDate', '') is null then concat('set start date to ', ${activityTable.eventData}->>'newStartDate')
        when ${activityTable.type} = 'start_date_changed' then concat('changed start date from ', ${activityTable.eventData}->>'oldStartDate', ' to ', ${activityTable.eventData}->>'newStartDate')
        when ${activityTable.type} = 'title_changed' then concat('changed title from "', coalesce(${activityTable.eventData}->>'oldTitle', ''), '" to "', coalesce(${activityTable.eventData}->>'newTitle', ''), '"')
        when ${activityTable.type} = 'description_changed' then 'changed the description'
        when ${activityTable.type} = 'position_changed' then 'changed the task position'
        when ${activityTable.type} = 'label_assigned' then concat('assigned label ', coalesce(${activityTable.eventData}->>'labelName', 'to the task'))
        when ${activityTable.type} = 'label_unassigned' then concat('removed label ', coalesce(${activityTable.eventData}->>'labelName', 'from the task'))
        when ${activityTable.type} = 'moved' and nullif(${activityTable.eventData}->>'fromProjectName', '') is not null and nullif(${activityTable.eventData}->>'toProjectName', '') is not null then concat('moved the task from ', ${activityTable.eventData}->>'fromProjectName', ' to ', ${activityTable.eventData}->>'toProjectName')
        when ${activityTable.type} = 'moved' then 'moved the task'
        when ${activityTable.type} in ('task', 'created') then 'created the task'
        else ''
      end`;
      const activityMatch = or(
        ilike(renderedActivityText, pattern),
        ilike(taskTable.title, pattern),
      );
      const activityRelevanceScore = sql<number>`case
        when ${activityTable.type} = 'comment' then 30
        else 20 end`;
      const activityScope = and(
        eq(taskTable.projectId, context.projectInternalId),
        activityKind,
        activityMatch,
      );
      const [activities, [{ count }]] = await Promise.all([
        this.database
          .select({
            id: activityTable.id,
            activityType: activityTable.type,
            content: activityTable.content,
            eventData: activityTable.eventData,
            createdAt: activityTable.createdAt,
            taskId: taskTable.id,
            taskTitle: taskTable.title,
            taskNumber: taskTable.number,
            priority: taskTable.priority,
            status: taskTable.status,
            actorName: liaUserTable.displayName,
          })
          .from(activityTable)
          .innerJoin(taskTable, eq(activityTable.taskId, taskTable.id))
          .leftJoin(liaUserTable, eq(activityTable.userId, liaUserTable.id))
          .where(activityScope)
          .orderBy(
            desc(activityRelevanceScore),
            desc(activityTable.createdAt),
            desc(activityTable.id),
          )
          .limit(input.limit),
        this.database
          .select({ count: sql<number>`count(*)` })
          .from(activityTable)
          .innerJoin(taskTable, eq(activityTable.taskId, taskTable.id))
          .where(activityScope),
      ]);
      activityCount = Number(count ?? 0);
      activityResults.push(
        ...activities.map((activity) => ({
          id: activity.id,
          type:
            activity.activityType === "comment"
              ? ("comment" as const)
              : ("activity" as const),
          title:
            activity.activityType === "comment"
              ? `Comment on ${activity.taskTitle}`
              : `${toDisplayCase(activity.activityType)} on ${activity.taskTitle}`,
          ...(() => {
            const content = getActivitySearchContent(
              activity.activityType,
              activity.content,
              activity.eventData,
            );
            return content ? { content } : {};
          })(),
          taskId: activity.taskId,
          taskNumber: Number(activity.taskNumber ?? 0),
          taskKey,
          ...(activity.priority ? { priority: activity.priority } : {}),
          status: activity.status,
          ...(activity.actorName ? { actorName: activity.actorName } : {}),
          createdAt: activity.createdAt.toISOString(),
          relevanceScore: activity.activityType === "comment" ? 30 : 20,
        })),
      );
    }

    return {
      results: [...taskResults, ...activityResults]
        .sort(
          (left, right) =>
            right.relevanceScore - left.relevanceScore ||
            right.createdAt.localeCompare(left.createdAt) ||
            right.id.localeCompare(left.id),
        )
        .slice(0, input.limit),
      totalCount: taskCount + activityCount,
      searchQuery: query,
    };
  }
}
