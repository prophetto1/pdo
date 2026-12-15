import { createHash } from "node:crypto";

export const PORTABLE_TASKER_SCHEMA = "lia.tasker.portable.v1" as const;

const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
const MAX_TASKS = 10_000;
const MAX_COMMENTS = 50_000;
const MAX_ACTIVITIES = 50_000;
const MAX_TOTAL_ENTITIES = 100_000;
const MAX_VALIDATION_ERRORS = 200;
const RELATION_TYPES = new Set(["subtask", "blocks", "related"]);
const RESERVED_COLUMN_SLUGS = new Set(["planned", "archived"]);

type PortableId = string;

export type PortableColumn = {
  id: PortableId;
  name: string;
  slug: string;
  position: number;
  icon: string | null;
  color: string | null;
  isFinal: boolean;
  createdAt: string;
  updatedAt: string;
};

export type PortableTask = {
  id: PortableId;
  number: number | null;
  title: string;
  description: string | null;
  status: string;
  columnId: PortableId | null;
  position: number | null;
  priority: string | null;
  startDate: string | null;
  dueDate: string | null;
  assigneeEmail: string | null;
  createdAt: string;
  updatedAt: string;
};

export type PortableLabel = {
  id: PortableId;
  name: string;
  color: string;
  createdAt: string;
  updatedAt: string;
};

export type PortableTaskLabel = {
  id: PortableId;
  taskId: PortableId;
  labelId: PortableId;
};

export type PortableComment = {
  id: PortableId;
  taskId: PortableId;
  authorEmail: string;
  content: string;
  createdAt: string;
  updatedAt: string;
};

export type PortableTaskRelation = {
  id: PortableId;
  sourceTaskId: PortableId;
  targetTaskId: PortableId;
  relationType: "subtask" | "blocks" | "related";
  createdAt: string;
};

export type PortableExternalLink = {
  id: PortableId;
  taskId: PortableId;
  resourceType: string;
  externalId: string;
  url: string;
  title: string | null;
  metadata: Record<string, unknown> | null;
  createdAt: string;
  updatedAt: string;
};

export type PortableActivity = {
  id: PortableId;
  taskId: PortableId;
  type: string;
  actorEmail: string | null;
  content: string | null;
  eventData: Record<string, unknown> | null;
  externalUserName: string | null;
  externalUserAvatar: string | null;
  externalSource: string | null;
  externalUrl: string | null;
  createdAt: string;
  updatedAt: string;
};

export type PortableTaskerDocument = {
  schema: typeof PORTABLE_TASKER_SCHEMA;
  exportedAt: string;
  source: {
    organizationPublicId: string;
    projectPublicId: string;
    taskKey: string;
  };
  entities: {
    columns: PortableColumn[];
    tasks: PortableTask[];
    labels: PortableLabel[];
    taskLabels: PortableTaskLabel[];
    comments: PortableComment[];
    relations: PortableTaskRelation[];
    externalLinks: PortableExternalLink[];
    activities: PortableActivity[];
  };
};

export type PortableEntityCounts = {
  columns: number;
  tasks: number;
  labels: number;
  taskLabels: number;
  comments: number;
  relations: number;
  externalLinks: number;
  activities: number;
  total: number;
};

export type PortableDocumentValidation = {
  document?: PortableTaskerDocument;
  digest?: string;
  counts: PortableEntityCounts;
  warnings: string[];
  errors: string[];
};

export type PortableImportTarget = {
  members: Array<{ userId: string; emailNormalized: string }>;
  columns: Array<{
    id: string;
    name: string;
    slug: string;
    position: number;
    icon: string | null;
    color: string | null;
    isFinal: boolean;
  }>;
  labels: Array<{ id: string; name: string; color: string }>;
  maxTaskNumber: number;
  maxTaskPosition: number;
};

export type PortableImportPlan = {
  warnings: string[];
  errors: string[];
  identityMatches: Record<string, string>;
  columns: Array<{
    sourceId: string;
    targetId: string | null;
    targetPosition: number;
  }>;
  labels: Array<{ sourceId: string; targetId: string | null }>;
  tasks: Array<{
    sourceId: string;
    targetNumber: number;
    targetPosition: number;
    assigneeUserId: string | null;
  }>;
};

class CappedValidationErrors extends Array<string> {
  private omitted = 0;

  override push(...items: string[]): number {
    for (const item of items) {
      if (this.length < MAX_VALIDATION_ERRORS) {
        Array.prototype.push.call(this, item);
      } else {
        this.omitted += 1;
      }
    }
    return this.length;
  }

  result(): string[] {
    return this.omitted > 0
      ? [...this, `Additional validation errors omitted (${this.omitted}).`]
      : [...this];
  }
}

const isInternalIdentityKey = (key: string): boolean => {
  const compact = key.replace(/[_-]/g, "").toLowerCase();
  return (
    compact.endsWith("userid") ||
    compact.endsWith("assigneeid") ||
    compact === "organizationinternalid" ||
    compact === "projectinternalid"
  );
};

const validatePortableNestedValue = (
  value: unknown,
  path: string,
  errors: string[],
  depth = 0,
): void => {
  if (depth > 50) {
    errors.push(`${path} exceeds the maximum portable metadata depth.`);
    return;
  }
  if (Array.isArray(value)) {
    value.forEach((entry, index) =>
      validatePortableNestedValue(entry, `${path}[${index}]`, errors, depth + 1),
    );
    return;
  }
  if (!isRecord(value)) return;
  for (const [key, entry] of Object.entries(value)) {
    if (isInternalIdentityKey(key)) {
      errors.push(`${path}.${key} is an internal Lia identity and is not portable.`);
      continue;
    }
    validatePortableNestedValue(entry, `${path}.${key}`, errors, depth + 1);
  }
};

export const sanitizePortableMetadata = (
  value: Record<string, unknown> | null,
): Record<string, unknown> | null => {
  if (value === null) return null;
  const sanitize = (entry: unknown): unknown => {
    if (Array.isArray(entry)) return entry.map(sanitize);
    if (!isRecord(entry)) return entry;
    return Object.fromEntries(
      Object.entries(entry)
        .filter(([key]) => !isInternalIdentityKey(key))
        .map(([key, nested]) => [key, sanitize(nested)]),
    );
  };
  return sanitize(value) as Record<string, unknown>;
};

const emptyCounts = (): PortableEntityCounts => ({
  columns: 0,
  tasks: 0,
  labels: 0,
  taskLabels: 0,
  comments: 0,
  relations: 0,
  externalLinks: 0,
  activities: 0,
  total: 0,
});

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const canonicalize = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (!isRecord(value)) return value;
  return Object.fromEntries(
    Object.keys(value)
      .sort()
      .map((key) => [key, canonicalize(value[key])]),
  );
};

export const portableTaskerDocumentDigest = (
  document: PortableTaskerDocument,
): string =>
  createHash("sha256")
    .update(JSON.stringify(canonicalize(document)), "utf8")
    .digest("hex");

const stringValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
): string => {
  const value = record[key];
  if (typeof value !== "string" || value.length === 0) {
    errors.push(`${path}.${key} must be a non-empty string.`);
    return "";
  }
  return value;
};

const nullableStringValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
): string | null => {
  const value = record[key];
  if (value === null) return null;
  if (typeof value !== "string") {
    errors.push(`${path}.${key} must be a string or null.`);
    return null;
  }
  return value;
};

const numberValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
  nullable = false,
): number | null => {
  const value = record[key];
  if (nullable && value === null) return null;
  if (typeof value !== "number" || !Number.isInteger(value)) {
    errors.push(`${path}.${key} must be an integer${nullable ? " or null" : ""}.`);
    return nullable ? null : 0;
  }
  return value;
};

const booleanValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
): boolean => {
  const value = record[key];
  if (typeof value !== "boolean") {
    errors.push(`${path}.${key} must be a boolean.`);
    return false;
  }
  return value;
};

const recordOrNullValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
): Record<string, unknown> | null => {
  const value = record[key];
  if (value === null) return null;
  if (!isRecord(value)) {
    errors.push(`${path}.${key} must be an object or null.`);
    return null;
  }
  return value;
};

const isoDateValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
  nullable = false,
): string | null => {
  const value = nullable
    ? nullableStringValue(record, key, path, errors)
    : stringValue(record, key, path, errors);
  if (value !== null && value !== "" && Number.isNaN(Date.parse(value))) {
    errors.push(`${path}.${key} must be an ISO-8601 timestamp${nullable ? " or null" : ""}.`);
  }
  return value;
};

const normalizedEmailValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
  nullable = false,
): string | null => {
  const value = nullable
    ? nullableStringValue(record, key, path, errors)
    : stringValue(record, key, path, errors);
  if (value === null || value === "") return value;
  const normalized = value.trim().toLowerCase();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalized)) {
    errors.push(`${path}.${key} must be a normalized email address${nullable ? " or null" : ""}.`);
  }
  if (value !== normalized) {
    errors.push(`${path}.${key} must already be normalized to lowercase.`);
  }
  return normalized;
};

const arrayValue = (
  record: Record<string, unknown>,
  key: string,
  path: string,
  errors: string[],
): unknown[] => {
  const value = record[key];
  if (!Array.isArray(value)) {
    errors.push(`${path}.${key} must be an array.`);
    return [];
  }
  return value;
};

const entityRecord = (
  value: unknown,
  path: string,
  errors: string[],
): Record<string, unknown> => {
  if (!isRecord(value)) {
    errors.push(`${path} must be an object.`);
    return {};
  }
  for (const key of Object.keys(value)) {
    if (isInternalIdentityKey(key)) {
      errors.push(`${path}.${key} is not portable and must be omitted.`);
    }
  }
  return value;
};

const uniqueIds = (
  kind: string,
  entities: Array<{ id: string }>,
  errors: string[],
) => {
  const ids = new Set<string>();
  for (const entity of entities) {
    if (ids.has(entity.id)) errors.push(`Duplicate ${kind} id: ${entity.id}.`);
    ids.add(entity.id);
  }
  return ids;
};

const parseDocument = (
  input: Record<string, unknown>,
  errors: string[],
): PortableTaskerDocument => {
  if (input.schema !== PORTABLE_TASKER_SCHEMA) {
    errors.push(`schema must be exactly ${PORTABLE_TASKER_SCHEMA}.`);
  }
  const exportedAt = isoDateValue(input, "exportedAt", "$", errors) ?? "";
  const source = entityRecord(input.source, "$.source", errors);
  const organizationPublicId = stringValue(
    source,
    "organizationPublicId",
    "$.source",
    errors,
  );
  const projectPublicId = stringValue(
    source,
    "projectPublicId",
    "$.source",
    errors,
  );
  const taskKey = stringValue(source, "taskKey", "$.source", errors);
  if (taskKey && !/^[A-Z0-9]{2,8}$/.test(taskKey)) {
    errors.push("$.source.taskKey must contain 2-8 uppercase ASCII letters or digits.");
  }

  const entityRoot = entityRecord(input.entities, "$.entities", errors);
  const rawColumns = arrayValue(entityRoot, "columns", "$.entities", errors);
  const rawTasks = arrayValue(entityRoot, "tasks", "$.entities", errors);
  const rawLabels = arrayValue(entityRoot, "labels", "$.entities", errors);
  const rawTaskLabels = arrayValue(
    entityRoot,
    "taskLabels",
    "$.entities",
    errors,
  );
  const rawComments = arrayValue(entityRoot, "comments", "$.entities", errors);
  const rawRelations = arrayValue(entityRoot, "relations", "$.entities", errors);
  const rawExternalLinks = arrayValue(
    entityRoot,
    "externalLinks",
    "$.entities",
    errors,
  );
  const rawActivities = arrayValue(
    entityRoot,
    "activities",
    "$.entities",
    errors,
  );

  const columns = rawColumns.map((value, index): PortableColumn => {
    const path = `$.entities.columns[${index}]`;
    const row = entityRecord(value, path, errors);
    const slug = stringValue(row, "slug", path, errors);
    if (slug && !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) {
      errors.push(`${path}.slug "${slug}" is not a lowercase Tasker slug.`);
    }
    if (RESERVED_COLUMN_SLUGS.has(slug)) {
      errors.push(`${path}.slug "${slug}" is reserved for a virtual task status.`);
    }
    return {
      id: stringValue(row, "id", path, errors),
      name: stringValue(row, "name", path, errors),
      slug,
      position: numberValue(row, "position", path, errors) ?? 0,
      icon: nullableStringValue(row, "icon", path, errors),
      color: nullableStringValue(row, "color", path, errors),
      isFinal: booleanValue(row, "isFinal", path, errors),
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
      updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
    };
  });

  const tasks = rawTasks.map((value, index): PortableTask => {
    const path = `$.entities.tasks[${index}]`;
    const row = entityRecord(value, path, errors);
    return {
      id: stringValue(row, "id", path, errors),
      number: numberValue(row, "number", path, errors, true),
      title: stringValue(row, "title", path, errors),
      description: nullableStringValue(row, "description", path, errors),
      status: stringValue(row, "status", path, errors),
      columnId: nullableStringValue(row, "columnId", path, errors),
      position: numberValue(row, "position", path, errors, true),
      priority: nullableStringValue(row, "priority", path, errors),
      startDate: isoDateValue(row, "startDate", path, errors, true),
      dueDate: isoDateValue(row, "dueDate", path, errors, true),
      assigneeEmail: normalizedEmailValue(
        row,
        "assigneeEmail",
        path,
        errors,
        true,
      ),
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
      updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
    };
  });

  const labels = rawLabels.map((value, index): PortableLabel => {
    const path = `$.entities.labels[${index}]`;
    const row = entityRecord(value, path, errors);
    return {
      id: stringValue(row, "id", path, errors),
      name: stringValue(row, "name", path, errors),
      color: stringValue(row, "color", path, errors),
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
      updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
    };
  });

  const taskLabels = rawTaskLabels.map((value, index): PortableTaskLabel => {
    const path = `$.entities.taskLabels[${index}]`;
    const row = entityRecord(value, path, errors);
    return {
      id: stringValue(row, "id", path, errors),
      taskId: stringValue(row, "taskId", path, errors),
      labelId: stringValue(row, "labelId", path, errors),
    };
  });

  const comments = rawComments.map((value, index): PortableComment => {
    const path = `$.entities.comments[${index}]`;
    const row = entityRecord(value, path, errors);
    return {
      id: stringValue(row, "id", path, errors),
      taskId: stringValue(row, "taskId", path, errors),
      authorEmail:
        normalizedEmailValue(row, "authorEmail", path, errors) ?? "",
      content: stringValue(row, "content", path, errors),
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
      updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
    };
  });

  const relations = rawRelations.map((value, index): PortableTaskRelation => {
    const path = `$.entities.relations[${index}]`;
    const row = entityRecord(value, path, errors);
    const relationType = stringValue(row, "relationType", path, errors);
    if (relationType && !RELATION_TYPES.has(relationType)) {
      errors.push(`${path}.relationType must be subtask, blocks, or related.`);
    }
    return {
      id: stringValue(row, "id", path, errors),
      sourceTaskId: stringValue(row, "sourceTaskId", path, errors),
      targetTaskId: stringValue(row, "targetTaskId", path, errors),
      relationType: relationType as PortableTaskRelation["relationType"],
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
    };
  });

  const externalLinks = rawExternalLinks.map(
    (value, index): PortableExternalLink => {
      const path = `$.entities.externalLinks[${index}]`;
      const row = entityRecord(value, path, errors);
      const url = stringValue(row, "url", path, errors);
      try {
        const parsed = new URL(url);
        if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
          throw new Error("unsupported protocol");
        }
      } catch {
        errors.push(`${path}.url must be an absolute HTTP(S) URL.`);
      }
      const metadata = recordOrNullValue(row, "metadata", path, errors);
      validatePortableNestedValue(metadata, `${path}.metadata`, errors);
      if ("integrationId" in row) {
        errors.push(
          `${path}.integrationId is a source-internal integration identity and must be omitted.`,
        );
      }
      return {
        id: stringValue(row, "id", path, errors),
        taskId: stringValue(row, "taskId", path, errors),
        resourceType: stringValue(row, "resourceType", path, errors),
        externalId: stringValue(row, "externalId", path, errors),
        url,
        title: nullableStringValue(row, "title", path, errors),
        metadata,
        createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
        updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
      };
    },
  );

  const activities = rawActivities.map((value, index): PortableActivity => {
    const path = `$.entities.activities[${index}]`;
    const row = entityRecord(value, path, errors);
    const eventData = recordOrNullValue(row, "eventData", path, errors);
    validatePortableNestedValue(eventData, `${path}.eventData`, errors);
    return {
      id: stringValue(row, "id", path, errors),
      taskId: stringValue(row, "taskId", path, errors),
      type: stringValue(row, "type", path, errors),
      actorEmail: normalizedEmailValue(row, "actorEmail", path, errors, true),
      content: nullableStringValue(row, "content", path, errors),
      eventData,
      externalUserName: nullableStringValue(
        row,
        "externalUserName",
        path,
        errors,
      ),
      externalUserAvatar: nullableStringValue(
        row,
        "externalUserAvatar",
        path,
        errors,
      ),
      externalSource: nullableStringValue(
        row,
        "externalSource",
        path,
        errors,
      ),
      externalUrl: nullableStringValue(row, "externalUrl", path, errors),
      createdAt: isoDateValue(row, "createdAt", path, errors) ?? "",
      updatedAt: isoDateValue(row, "updatedAt", path, errors) ?? "",
    };
  });

  const columnIds = uniqueIds("column", columns, errors);
  const taskIds = uniqueIds("task", tasks, errors);
  const labelIds = uniqueIds("label", labels, errors);
  uniqueIds("task label assignment", taskLabels, errors);
  uniqueIds("comment", comments, errors);
  uniqueIds("relation", relations, errors);
  uniqueIds("external link", externalLinks, errors);
  uniqueIds("activity", activities, errors);

  const uniqueNaturalKeys = <T>(
    kind: string,
    entities: T[],
    keyOf: (entity: T) => string,
  ) => {
    const keys = new Set<string>();
    for (const entity of entities) {
      const key = keyOf(entity);
      if (keys.has(key)) errors.push(`Duplicate ${kind} ${key}.`);
      keys.add(key);
    }
  };
  uniqueNaturalKeys("column slug", columns, (column) => column.slug);
  uniqueNaturalKeys("label name", labels, (label) => label.name);
  uniqueNaturalKeys(
    "task-label pair",
    taskLabels,
    (assignment) => `${assignment.taskId} / ${assignment.labelId}`,
  );
  uniqueNaturalKeys(
    "relation edge",
    relations,
    (relation) => {
      const [firstTaskId, secondTaskId] = [
        relation.sourceTaskId,
        relation.targetTaskId,
      ].sort();
      return `${firstTaskId} / ${secondTaskId} / ${relation.relationType}`;
    },
  );

  const columnsById = new Map(columns.map((column) => [column.id, column]));
  for (const task of tasks) {
    if (task.columnId && !columnIds.has(task.columnId)) {
      errors.push(`Task ${task.id} references missing column ${task.columnId}.`);
      continue;
    }
    if (task.columnId) {
      const column = columnsById.get(task.columnId);
      if (column && task.status !== column.slug) {
        errors.push(
          `Task ${task.id} status ${task.status} does not match column ${column.id} slug ${column.slug}.`,
        );
      }
    } else if (!RESERVED_COLUMN_SLUGS.has(task.status)) {
      errors.push(
        `Task ${task.id} must use planned or archived without a column.`,
      );
    }
  }
  for (const assignment of taskLabels) {
    if (!taskIds.has(assignment.taskId)) {
      errors.push(
        `Task label ${assignment.id} references missing task ${assignment.taskId}.`,
      );
    }
    if (!labelIds.has(assignment.labelId)) {
      errors.push(
        `Task label ${assignment.id} references missing label ${assignment.labelId}.`,
      );
    }
  }
  for (const comment of comments) {
    if (!taskIds.has(comment.taskId)) {
      errors.push(`Comment ${comment.id} references missing task ${comment.taskId}.`);
    }
  }
  for (const relation of relations) {
    if (relation.sourceTaskId === relation.targetTaskId) {
      errors.push(`Relation ${relation.id} cannot connect a task to itself.`);
    }
    if (!taskIds.has(relation.sourceTaskId)) {
      errors.push(
        `Relation ${relation.id} references missing source task ${relation.sourceTaskId}.`,
      );
    }
    if (!taskIds.has(relation.targetTaskId)) {
      errors.push(
        `Relation ${relation.id} references missing target task ${relation.targetTaskId}.`,
      );
    }
  }
  for (const link of externalLinks) {
    if (!taskIds.has(link.taskId)) {
      errors.push(`External link ${link.id} references missing task ${link.taskId}.`);
    }
  }
  for (const activity of activities) {
    if (!taskIds.has(activity.taskId)) {
      errors.push(`Activity ${activity.id} references missing task ${activity.taskId}.`);
    }
  }

  return {
    schema: PORTABLE_TASKER_SCHEMA,
    exportedAt,
    source: { organizationPublicId, projectPublicId, taskKey },
    entities: {
      columns,
      tasks,
      labels,
      taskLabels,
      comments,
      relations,
      externalLinks,
      activities,
    },
  };
};

export const validatePortableTaskerDocument = (
  input: unknown,
): PortableDocumentValidation => {
  const counts = emptyCounts();
  const errors = new CappedValidationErrors();
  const warnings: string[] = [];
  if (!isRecord(input)) {
    return {
      counts,
      warnings,
      errors: ["Portable Tasker document must be a JSON object."],
    };
  }

  let inputBytes: number;
  try {
    inputBytes = Buffer.byteLength(JSON.stringify(input), "utf8");
  } catch {
    return {
      counts,
      warnings,
      errors: ["Portable Tasker document must be finite JSON."],
    };
  }
  if (inputBytes > MAX_DOCUMENT_BYTES) {
    errors.push("Portable Tasker document exceeds the 10 MiB limit.");
  }

  if (isRecord(input.entities)) {
    for (const key of Object.keys(counts) as Array<keyof PortableEntityCounts>) {
      if (key === "total") continue;
      const rawEntities = input.entities[key];
      counts[key] = Array.isArray(rawEntities) ? rawEntities.length : 0;
    }
  }
  counts.total =
    counts.columns +
    counts.tasks +
    counts.labels +
    counts.taskLabels +
    counts.comments +
    counts.relations +
    counts.externalLinks +
    counts.activities;
  if (counts.tasks > MAX_TASKS) errors.push("Task count exceeds 10,000.");
  if (counts.comments > MAX_COMMENTS) {
    errors.push("Comment count exceeds 50,000.");
  }
  if (counts.activities > MAX_ACTIVITIES) {
    errors.push("Activity count exceeds 50,000.");
  }
  if (counts.total > MAX_TOTAL_ENTITIES) {
    errors.push("Total entity count exceeds 100,000.");
  }
  if (errors.length > 0) {
    return { counts, warnings, errors: errors.result() };
  }

  const document = parseDocument(input, errors);
  for (const key of Object.keys(counts) as Array<keyof PortableEntityCounts>) {
    if (key === "total") continue;
    counts[key] = document.entities[key].length;
  }
  counts.total =
    counts.columns +
    counts.tasks +
    counts.labels +
    counts.taskLabels +
    counts.comments +
    counts.relations +
    counts.externalLinks +
    counts.activities;

  if (errors.length > 0) {
    return { counts, warnings, errors: errors.result() };
  }
  return {
    document,
    digest: portableTaskerDocumentDigest(document),
    counts,
    warnings,
    errors: errors.result(),
  };
};

const compatibleColumn = (
  source: PortableColumn,
  target: PortableImportTarget["columns"][number],
) =>
  source.name === target.name &&
  source.icon === target.icon &&
  source.color === target.color &&
  source.isFinal === target.isFinal;

export const planPortableTaskerImport = (
  document: PortableTaskerDocument,
  target: PortableImportTarget,
): PortableImportPlan => {
  const warnings: string[] = [];
  const errors: string[] = [];
  const members = new Map(
    target.members.map((member) => [
      member.emailNormalized.trim().toLowerCase(),
      member.userId,
    ]),
  );
  const referencedEmails = new Set<string>();
  for (const task of document.entities.tasks) {
    if (task.assigneeEmail) referencedEmails.add(task.assigneeEmail);
  }
  for (const comment of document.entities.comments) {
    referencedEmails.add(comment.authorEmail);
  }
  const identityMatches: Record<string, string> = {};
  for (const email of [...referencedEmails].sort()) {
    const userId = members.get(email);
    if (userId) identityMatches[email] = userId;
  }

  const missingAssignees = new Set(
    document.entities.tasks
      .map((task) => task.assigneeEmail)
      .filter((email): email is string => Boolean(email && !members.has(email))),
  );
  for (const email of [...missingAssignees].sort()) {
    warnings.push(`Assignee ${email} will import as unassigned.`);
  }
  const missingCommentAuthors = new Set(
    document.entities.comments
      .map((comment) => comment.authorEmail)
      .filter((email) => !members.has(email)),
  );
  for (const email of [...missingCommentAuthors].sort()) {
    warnings.push(
      `Comment author ${email} is not an active target project member and will be preserved as external provenance.`,
    );
  }

  const targetColumns = new Map(target.columns.map((column) => [column.slug, column]));
  let nextColumnPosition =
    target.columns.reduce(
      (highest, column) => Math.max(highest, column.position),
      -1,
    ) + 1;
  const columns = document.entities.columns.map((column) => {
    const existing = targetColumns.get(column.slug);
    if (existing && !compatibleColumn(column, existing)) {
      errors.push(`Target column slug ${column.slug} has an incompatible definition.`);
    }
    const targetPosition = existing?.position ?? nextColumnPosition++;
    return {
      sourceId: column.id,
      targetId: existing?.id ?? null,
      targetPosition,
    };
  });

  const targetLabels = new Map(target.labels.map((label) => [label.name, label]));
  const labels = document.entities.labels.map((label) => {
    const existing = targetLabels.get(label.name);
    if (existing && existing.color !== label.color) {
      errors.push(`Target label ${label.name} has an incompatible color.`);
    }
    return { sourceId: label.id, targetId: existing?.id ?? null };
  });

  const tasks = document.entities.tasks.map((task, index) => ({
    sourceId: task.id,
    targetNumber: target.maxTaskNumber + index + 1,
    targetPosition: target.maxTaskPosition + index + 1,
    assigneeUserId: task.assigneeEmail
      ? members.get(task.assigneeEmail) ?? null
      : null,
  }));

  const activityCount = document.entities.activities.length;
  if (activityCount > 0) {
    warnings.push(
      `${activityCount} activity ${activityCount === 1 ? "record is" : "records are"} archival only and will not be replayed.`,
    );
  }

  return { warnings, errors, identityMatches, columns, labels, tasks };
};
