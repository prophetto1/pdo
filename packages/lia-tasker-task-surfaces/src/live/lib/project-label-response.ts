export type ProjectLabelRecord = {
  id: string;
  name: string;
  color: string;
  createdAt: string;
  taskId: string | null;
  workspaceId: string;
};

const nonEmptyString = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0;

export function decodeProjectLabels(
  value: unknown,
  expected: { workspaceId: string; taskId?: string },
): ProjectLabelRecord[] {
  if (!Array.isArray(value)) {
    throw new Error("Tasker label response must be an array.");
  }
  const seen = new Set<string>();
  return value.map((candidate) => {
    if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
      throw new Error("Tasker label response contains an invalid row.");
    }
    const row = candidate as Record<string, unknown>;
    if (
      !nonEmptyString(row.id) ||
      !nonEmptyString(row.name) ||
      !nonEmptyString(row.color) ||
      !nonEmptyString(row.createdAt) ||
      !nonEmptyString(row.workspaceId) ||
      row.workspaceId !== expected.workspaceId ||
      !(row.taskId === null || nonEmptyString(row.taskId)) ||
      (expected.taskId !== undefined && row.taskId !== expected.taskId)
    ) {
      throw new Error("Tasker label response does not match the mounted scope.");
    }
    if (seen.has(row.id)) {
      throw new Error("Tasker label response contains a duplicate label ID.");
    }
    seen.add(row.id);
    return {
      id: row.id,
      name: row.name,
      color: row.color,
      createdAt: row.createdAt,
      taskId: row.taskId,
      workspaceId: row.workspaceId,
    };
  });
}
