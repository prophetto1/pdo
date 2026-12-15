export type TaskerRealtimeMessage = {
  type: string;
  projectId: string;
  taskId?: string;
  sourceTaskId?: string;
  targetTaskId?: string;
};

export type TaskerRealtimeScope = Readonly<{
  organizationPublicId: string;
  projectPublicId: string;
}>;

export type TaskerRealtimeConnection = {
  send(payload: string): unknown;
  close?(code?: number, reason?: string): unknown;
};

export type TaskerRealtimeConnectionOptions = {
  userId?: string;
  expiresAt?: Date;
  now?: () => Date;
  authorizeDelivery?: (deliver: () => void) => Promise<boolean>;
};

type ConnectionRecord = {
  connection: TaskerRealtimeConnection;
  userId: string | null;
  expiresAt: Date | null;
  now: () => Date;
  authorizeDelivery?: (deliver: () => void) => Promise<boolean>;
  expirationTimer: ReturnType<typeof setTimeout> | null;
};

type ProjectConnections = Map<string, Set<ConnectionRecord>>;

const captureScope = (scope: TaskerRealtimeScope): TaskerRealtimeScope => {
  if (
    !scope ||
    typeof scope.organizationPublicId !== "string" ||
    scope.organizationPublicId.length === 0 ||
    typeof scope.projectPublicId !== "string" ||
    scope.projectPublicId.length === 0
  ) {
    throw new TypeError(
      "Tasker realtime scope requires organization and project public IDs.",
    );
  }
  return {
    organizationPublicId: scope.organizationPublicId,
    projectPublicId: scope.projectPublicId,
  };
};

export interface TaskerRealtimePublisher {
  publish(scope: TaskerRealtimeScope, message: TaskerRealtimeMessage): void;
}

export class TaskerRealtimeHub implements TaskerRealtimePublisher {
  private readonly organizationConnections = new Map<
    string,
    ProjectConnections
  >();

  addConnection(
    scope: TaskerRealtimeScope,
    connection: TaskerRealtimeConnection,
    options: TaskerRealtimeConnectionOptions = {},
  ): () => void {
    const routingScope = captureScope(scope);
    const connections = this.getOrCreateConnections(routingScope);
    const record: ConnectionRecord = {
      connection,
      userId: options.userId ?? null,
      expiresAt: options.expiresAt ?? null,
      now: options.now ?? (() => new Date()),
      authorizeDelivery: options.authorizeDelivery,
      expirationTimer: null,
    };
    if (record.expiresAt) {
      const delay = Math.max(0, record.expiresAt.getTime() - record.now().getTime());
      record.expirationTimer = setTimeout(() => {
        this.dropConnection(
          routingScope,
          record,
          1008,
          "Tasker session expired",
        );
      }, delay);
      record.expirationTimer.unref?.();
    }
    connections.add(record);
    return () => this.removeConnection(routingScope, connection);
  }

  removeConnection(
    scope: TaskerRealtimeScope,
    connection: TaskerRealtimeConnection,
  ): void {
    const routingScope = captureScope(scope);
    const connections = this.getConnections(routingScope);
    if (!connections) return;
    for (const record of connections) {
      if (record.connection !== connection) continue;
      if (record.expirationTimer) clearTimeout(record.expirationTimer);
      connections.delete(record);
    }
    this.removeEmptyScope(routingScope, connections);
  }

  publish(scope: TaskerRealtimeScope, message: TaskerRealtimeMessage): void {
    this.publishMatching(scope, message, () => true);
  }

  publishToUser(
    scope: TaskerRealtimeScope,
    userId: string,
    message: TaskerRealtimeMessage,
  ): void {
    this.publishMatching(
      scope,
      message,
      (record) => record.userId === userId,
    );
  }

  private getConnections(
    scope: TaskerRealtimeScope,
  ): Set<ConnectionRecord> | undefined {
    return this.organizationConnections
      .get(scope.organizationPublicId)
      ?.get(scope.projectPublicId);
  }

  private getOrCreateConnections(
    scope: TaskerRealtimeScope,
  ): Set<ConnectionRecord> {
    let projects = this.organizationConnections.get(scope.organizationPublicId);
    if (!projects) {
      projects = new Map();
      this.organizationConnections.set(scope.organizationPublicId, projects);
    }
    let connections = projects.get(scope.projectPublicId);
    if (!connections) {
      connections = new Set();
      projects.set(scope.projectPublicId, connections);
    }
    return connections;
  }

  private removeEmptyScope(
    scope: TaskerRealtimeScope,
    connections: Set<ConnectionRecord>,
  ): void {
    if (connections.size > 0) return;
    const projects = this.organizationConnections.get(scope.organizationPublicId);
    if (projects?.get(scope.projectPublicId) !== connections) return;
    projects.delete(scope.projectPublicId);
    if (projects.size === 0) {
      this.organizationConnections.delete(scope.organizationPublicId);
    }
  }

  private publishMatching(
    scope: TaskerRealtimeScope,
    message: TaskerRealtimeMessage,
    matches: (record: ConnectionRecord) => boolean,
  ): void {
    const routingScope = captureScope(scope);
    const connections = this.getConnections(routingScope);
    if (!connections) return;
    const payload = JSON.stringify(message);
    for (const record of connections) {
      if (!matches(record)) continue;
      this.deliver(routingScope, record, payload);
    }
    this.removeEmptyScope(routingScope, connections);
  }

  private deliver(
    scope: TaskerRealtimeScope,
    record: ConnectionRecord,
    payload: string,
  ): void {
    if (
      record.expiresAt &&
      record.expiresAt.getTime() <= record.now().getTime()
    ) {
      this.dropConnection(scope, record, 1008, "Tasker session expired");
      return;
    }
    const send = () => {
      const liveConnections = this.getConnections(scope);
      if (!liveConnections?.has(record)) return;
      if (
        record.expiresAt &&
        record.expiresAt.getTime() <= record.now().getTime()
      ) {
        this.dropConnection(scope, record, 1008, "Tasker session expired");
        return;
      }
      try {
        record.connection.send(payload);
      } catch {
        this.dropConnection(scope, record);
      }
    };
    if (!record.authorizeDelivery) {
      send();
      return;
    }
    void record.authorizeDelivery(send).then(
      (authorized) => {
        if (!authorized) {
          this.dropConnection(scope, record, 1008, "Tasker access revoked");
        }
      },
      () => {
        this.dropConnection(scope, record, 1008, "Tasker access revoked");
      },
    );
  }

  private dropConnection(
    scope: TaskerRealtimeScope,
    record: ConnectionRecord,
    code?: number,
    reason?: string,
  ): void {
    const connections = this.getConnections(scope);
    if (!connections || !connections.delete(record)) return;
    if (record.expirationTimer) clearTimeout(record.expirationTimer);
    try {
      record.connection.close?.(code, reason);
    } catch {
      // The record is already removed; a failed close needs no retry.
    }
    this.removeEmptyScope(scope, connections);
  }
}
