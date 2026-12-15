/** Presentation and user intent only. The host owns wire models, requests and authority. */
export type NativeTaskSurfaceScope = Readonly<{
  accountUserId: string;
  organizationPublicId: string;
  projectPublicId: string;
}>;

export type NativeTaskSummary = Readonly<{
  id: string;
  projectId: string;
  title: string;
  number: number | null;
  position: number | null;
  status: string;
  priority: string | null;
  description: string | null;
  /** False means omitted from this read, never an instruction to clear content. */
  descriptionIncluded: boolean;
  startDate: string | null;
  dueDate: string | null;
  createdAt: string;
  /** Compatibility name for current assignee widgets; this is not creator identity. */
  userId: string | null;
  assigneeId: string | null;
  assigneeName: string | null;
  assigneeImage: string | null;
  parentTaskId: string | null;
  subtaskDepth: number;
  labels: ReadonlyArray<Readonly<{ id: string; name: string; color: string }>>;
  externalLinks: ReadonlyArray<
    Readonly<{
      id: string;
      taskId: string;
      integrationId: string | null;
      resourceType: string;
      externalId: string;
      url: string;
      title: string | null;
      metadata: Readonly<Record<string, unknown>> | null;
    }>
  >;
}>;

export type NativeTaskDetail = Omit<NativeTaskSummary, "descriptionIncluded"> &
  Readonly<{ descriptionIncluded: true; descendantCount: number }>;

export type NativeTaskBoard = Readonly<{
  id: string;
  workspaceId: string;
  name: string;
  description: string | null;
  /** Server task key, retained under the existing presentation name. */
  slug: string;
  columns: ReadonlyArray<
    Readonly<{
      id: string;
      slug: string;
      name: string;
      icon: string | null;
      isFinal: boolean;
      tasks: ReadonlyArray<NativeTaskSummary>;
    }>
  >;
  plannedTasks: ReadonlyArray<NativeTaskSummary>;
  archivedTasks: ReadonlyArray<NativeTaskSummary>;
  unmappedTasks: ReadonlyArray<NativeTaskSummary>;
  total: number;
}>;

export type NativeTaskActivity = Readonly<{
  id: string;
  taskId: string;
  type: string;
  userId: string | null;
  content: string | null;
  eventData: Readonly<Record<string, unknown>> | null;
  externalUserName: string | null;
  externalUserAvatar: string | null;
  externalSource: string | null;
  externalUrl: string | null;
  createdAt: string;
}>;
export type NativeTaskActivityCollection = Readonly<{
  items: ReadonlyArray<NativeTaskActivity>;
  total: number;
}>;

type IntentFields = {
  title: string;
  description: string;
  status: string;
  priority: "no-priority" | "low" | "medium" | "high" | "urgent";
  assigneeId: string | null;
  startDate: string | null;
  dueDate: string | null;
};
/** Intent contains only fields the user chose, never a copied task snapshot. */
export type NativeTaskCreateIntent = Readonly<
  Pick<IntentFields, "title"> & Partial<Omit<IntentFields, "title">>
>;
export type NativeTaskPatchIntent = Readonly<
  Partial<IntentFields & { position: number }>
>;
export type NativeTaskOperation = "create" | "patch";

/** Assigned identity only; confirmation arrives separately in a save receipt. */
export type NativeTaskCommandMetadata = Readonly<{
  operation: NativeTaskOperation;
  commandId: string;
  taskId: string | null;
}>;
export type NativeTaskCommandOptions = Readonly<{
  onCommand?: (metadata: NativeTaskCommandMetadata) => void;
  isCurrent?: () => boolean;
}>;

export type NativeTaskCommandState = Readonly<{
  operation: NativeTaskOperation;
  commandId: string;
  phase: "sending" | "unknown" | "retryable" | "rejected" | "committed";
  taskId: string | null;
  referenceId: string | null;
  message: string;
  canRetry: boolean;
  canAbandon: boolean;
  checking: boolean;
}>;
/** Confirmation metadata only. Read current state; never paint a historical save body. */
export type NativeTaskSaveReceipt = Readonly<{
  operation: NativeTaskOperation;
  commandId: string;
  taskId: string;
}>;

export type NativeTaskQuery<T> = Readonly<{
  queryKey: readonly unknown[];
  queryFn: (context: { signal?: AbortSignal }) => Promise<T>;
  retry: false;
}>;
export type NativeTaskSurface = Readonly<{
  scope: NativeTaskSurfaceScope;
  /** Opaque lifecycle identity for a future keyed form boundary; not authorization. */
  identity: string;
  /** This consumer's exact live command lease, independent of shared readers. */
  isCurrent: () => boolean;
  /** Refetch this live host's board, task details and activity after a compatibility write or event. */
  refreshReads: () => void;
  queries: Readonly<{
    board: () => NativeTaskQuery<NativeTaskBoard>;
    task: (taskId: string) => NativeTaskQuery<NativeTaskDetail>;
    activity: (taskId: string) => NativeTaskQuery<NativeTaskActivityCollection>;
  }>;
  commands: Readonly<{
    create: (
      intent: NativeTaskCreateIntent,
      options?: NativeTaskCommandOptions,
    ) => Promise<NativeTaskSaveReceipt>;
    patch: (
      taskId: string,
      intent: NativeTaskPatchIntent,
      options?: NativeTaskCommandOptions,
    ) => Promise<NativeTaskSaveReceipt>;
    getSnapshot: (
      operation: NativeTaskOperation,
    ) => NativeTaskCommandState | null;
    subscribe: (listener: () => void) => () => void;
    onResolved: (
      listener: (receipt: NativeTaskSaveReceipt) => void,
    ) => () => void;
    check: (
      operation: NativeTaskOperation,
      commandId: string,
    ) => Promise<NativeTaskCommandState | null>;
    retry: (
      operation: NativeTaskOperation,
      commandId: string,
    ) => Promise<NativeTaskSaveReceipt>;
    abandon: (operation: NativeTaskOperation, commandId: string) => boolean;
  }>;
}>;
