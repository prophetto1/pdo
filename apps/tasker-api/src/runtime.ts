import { createNodeWebSocket } from "@hono/node-ws";
import { drizzle } from "drizzle-orm/node-postgres";
import { Pool } from "pg";

import { DrizzleActivityService } from "./activity/service.js";
import { createTaskerApp } from "./app.js";
import { DrizzleColumnService } from "./column/service.js";
import { resolveTaskerProjectAccess } from "./current-project-membership.js";
import * as schema from "./database/schema.js";
import { DrizzleTaskerSessionStore } from "./database/session-store.js";
import { DrizzleExternalLinkService } from "./external-link/service.js";
import { DrizzleLabelService } from "./label/service.js";
import {
  createLiaApiKeyContextResolver,
  createLiaAuthorizationCodeRedeemer,
} from "./lia-client.js";
import { createLiaTaskCoordinator } from "./lia-task-command.js";
import { NativeTaskTelemetry, NativeTaskTelemetryStartupError } from "./lia-task-telemetry.js";
import { emitTaskerStructuredLog } from "./observability.js";
import { createPdoAuthorizationCodeRedeemer, isPdoTaskerReady } from "./pdo-host.js";
import { createPdoTaskerRoutes } from "./pdo-native-routes.js";
import { DrizzleNoteService } from "./note/service.js";
import { DrizzleNoteSceneService } from "./note-scene/service.js";
import { DrizzleNotificationService } from "./notification/service.js";
import { DrizzleTaskerPortabilityService } from "./portability/service.js";
import { DrizzleProjectService } from "./project/service.js";
import { DrizzleTaskerSearchService } from "./search/service.js";
import {
  DrizzleDueDateReminderService,
  DueDateReminderScheduler,
} from "./scheduler/due-date-reminders.js";
import { TaskerRealtimeHub } from "./realtime/hub.js";
import {
  createNotificationCreatedRealtimeListener,
  withActivityRealtime,
  withLabelRealtime,
  withTaskRealtime,
  withTaskRelationRealtime,
} from "./realtime/service-adapters.js";
import { registerTaskerWebSocketRoutes } from "./realtime/websocket.js";
import type { TaskerRuntimeConfig } from "./runtime-config.js";
import { DrizzleTaskRelationService } from "./task-relation/service.js";
import { DrizzleTaskSettingsService } from "./task-settings/service.js";
import { DrizzleTaskService } from "./task/service.js";

export const createTaskerWebSocketCloser = (
  webSocketServer: ReturnType<typeof createNodeWebSocket>["wss"],
) => {
  let closing: Promise<void> | undefined;
  return (): Promise<void> => {
    if (closing) return closing;
    closing = new Promise<void>((resolve, reject) => {
      // ws.close() allows a much longer peer handshake timeout. Bound only the
      // upgraded connections, leaving accepted HTTP work to drain normally.
      const terminateRemaining = setTimeout(() => {
        for (const client of webSocketServer.clients) client.terminate();
      }, 1_000);
      terminateRemaining.unref();
      webSocketServer.close((error?: Error) => {
        clearTimeout(terminateRemaining);
        if (error) reject(error);
        else resolve();
      });
      for (const client of webSocketServer.clients) {
        client.close(1001, "Tasker is shutting down");
      }
    });
    return closing;
  };
};

export class TaskerRuntimeStartupError extends Error {
  constructor(readonly cleanup: Promise<void>) { super("Tasker runtime startup failed"); }
}

export const createTaskerRuntime = (config: TaskerRuntimeConfig) => {
  // Register the partial owner before constructors can start background resources.
  const owned: { pool?: Pool; telemetry?: NativeTaskTelemetry;
    reminders?: DueDateReminderScheduler; closeWebSockets?: () => Promise<void> } = {};
  let closing: Promise<void> | undefined;
  const close = (): Promise<void> => {
    closing ??= (async () => {
      try { await owned.closeWebSockets?.(); }
      finally {
        try { await owned.reminders?.stop(); }
        finally {
          try { await owned.telemetry?.close(); }
          finally { await owned.pool?.end(); }
        }
      }
    })();
    return closing;
  };
  try {
  const mode = config.taskTelemetryMode ?? "none";
  if (!["none", "console"].includes(mode) || (mode === "console" && !config.privateTasks && !config.pdoHost))
    throw new Error("Invalid native task telemetry configuration");
  const pool = owned.pool = new Pool({ connectionString: config.databaseUrl, connectionTimeoutMillis: 5000 });
  const telemetry = mode === "console"
    ? owned.telemetry = new NativeTaskTelemetry(config.pdoHost?.lane ?? config.privateTasks!.lane,
      { host: config.pdoHost ? "pdo" : "lia" }) : undefined;
  const database = drizzle(pool, { schema });
  const sessionStore = new DrizzleTaskerSessionStore(database);
  const realtime = new TaskerRealtimeHub();
  const notificationCreated =
    createNotificationCreatedRealtimeListener(realtime);
  const executeNativeTask = createLiaTaskCoordinator(() => pool.connect(), {
    onTaskChanged: ({ context, taskId }) => {
      realtime.publish(
        {
          organizationPublicId: context.organizationPublicId,
          projectPublicId: context.projectPublicId,
        },
        { type: "TASK_UPDATED", projectId: context.projectPublicId, taskId },
      );
    },
    onNotificationsCreated: (event) =>
      notificationCreated({
        ...event,
        recipientUserIds: [...event.recipientUserIds],
      }),
    onCommittedAudit: emitTaskerStructuredLog,
  }, telemetry);
  const reminderScheduler = config.remindersEnabled
    ? new DueDateReminderScheduler(
        new DrizzleDueDateReminderService(database, notificationCreated),
      )
    : null;
  if (reminderScheduler) owned.reminders = reminderScheduler;

  const app = createTaskerApp({
    redeemAuthorizationCode: config.pdoHost ? createPdoAuthorizationCodeRedeemer(config.pdoHost) : createLiaAuthorizationCodeRedeemer({
      liaApiBaseUrl: config.liaApiBaseUrl,
    }),
    resolveApiKeyContext: config.pdoHost ? undefined : createLiaApiKeyContextResolver({
      liaApiBaseUrl: config.liaApiBaseUrl,
    }),
    pdoBrowser: Boolean(config.pdoHost),
    nativeRoutes: config.pdoHost ? createPdoTaskerRoutes(executeNativeTask) : undefined,
    resolveProjectAccess: (context, access) =>
      resolveTaskerProjectAccess(database, context, {
        access,
        lockAuthorityRows: false,
      }),
    sessionStore,
    sessionReader: sessionStore,
    allowedOrigins: config.allowedOrigins,
    secureCookies: config.secureCookies,
    publicBaseUrl: config.publicBaseUrl,
    services: {
      activity: withActivityRealtime(
        new DrizzleActivityService(database, notificationCreated),
        realtime,
      ),
      column: new DrizzleColumnService(database, config.moveEnabled),
      externalLink: new DrizzleExternalLinkService(database),
      label: withLabelRealtime(new DrizzleLabelService(database), realtime),
      note: new DrizzleNoteService(database),
      noteScene: new DrizzleNoteSceneService(database),
      notification: new DrizzleNotificationService(database),
      portability: new DrizzleTaskerPortabilityService(database),
      project: new DrizzleProjectService(database, config.moveEnabled),
      search: new DrizzleTaskerSearchService(database),
      task: withTaskRealtime(
        new DrizzleTaskService(
          database,
          notificationCreated,
          config.moveEnabled,
        ),
        realtime,
      ),
      taskRelation: withTaskRelationRealtime(
        new DrizzleTaskRelationService(database),
        realtime,
      ),
      taskSettings: new DrizzleTaskSettingsService(database),
    },
  });
  const pdoHost = config.pdoHost;
  if (pdoHost) {
    app.get("/ready", async (context) => {
      const ready = await isPdoTaskerReady(pool, pdoHost).catch(() => false);
      context.header("Cache-Control", "no-store");
      return ready ? context.json({ status: "ok" }) : context.json({ status: "unavailable" }, 503);
    });
  }
  const webSocket = createNodeWebSocket({ app });
  const closeWebSockets = owned.closeWebSockets = createTaskerWebSocketCloser(webSocket.wss);
  registerTaskerWebSocketRoutes({
    app,
    hub: realtime,
    sessionReader: sessionStore,
    upgradeWebSocket: webSocket.upgradeWebSocket,
    allowedOrigins: config.allowedOrigins,
    pdoBrowser: Boolean(pdoHost),
    resolveProjectAccess: (context, access) =>
      resolveTaskerProjectAccess(database, context, {
        access,
        lockAuthorityRows: false,
      }),
    authorizeDelivery: async (context, deliver) => {
      try {
        await database.transaction(async (transaction) => {
          const scopedDatabase = transaction as unknown as typeof database;
          await resolveTaskerProjectAccess(scopedDatabase, context, {
            access: "read",
            lockAuthorityRows: true,
          });
          deliver();
        });
        return true;
      } catch {
        return false;
      }
    },
  });
  reminderScheduler?.start();

  return {
    app,
    executeNativeTask,
    nativeTaskTelemetry: telemetry,
    injectWebSocket: webSocket.injectWebSocket,
    closeWebSockets,
    close,
  };
  } catch (error) {
    const cleanup = Promise.allSettled([
      close(), ...(error instanceof NativeTaskTelemetryStartupError ? [error.cleanup] : []),
    ]).then(() => undefined);
    throw new TaskerRuntimeStartupError(cleanup);
  }
};
