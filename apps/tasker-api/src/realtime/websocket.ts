import type { NodeWebSocket } from "@hono/node-ws";
import type { Hono } from "hono";

import {
  resolveTaskerSessionFromRequest,
  type TaskerHonoEnvironment,
  type TaskerSessionReader,
} from "../session-auth.js";
import type {
  TaskerAuthorizationContext,
  TaskerProjectAccessResolver,
} from "../app.js";
import type { TaskerRealtimeHub } from "./hub.js";

type RegisterTaskerWebSocketRoutesOptions = {
  app: Hono<TaskerHonoEnvironment>;
  hub: TaskerRealtimeHub;
  sessionReader: TaskerSessionReader;
  upgradeWebSocket: NodeWebSocket["upgradeWebSocket"];
  allowedOrigins?: string[];
  resolveProjectAccess: TaskerProjectAccessResolver;
  authorizeDelivery: (
    context: TaskerAuthorizationContext,
    deliver: () => void,
  ) => Promise<boolean>;
  now?: () => Date;
  pdoBrowser?: boolean;
};

const exactOrigin = (value: string | undefined): string | null => {
  if (!value || value === "null") return null;
  try {
    const parsed = new URL(value);
    return parsed.origin === value &&
      (parsed.protocol === "https:" || parsed.protocol === "http:")
      ? parsed.origin
      : null;
  } catch {
    return null;
  }
};

export function registerTaskerWebSocketRoutes({
  app,
  hub,
  sessionReader,
  upgradeWebSocket,
  allowedOrigins = [],
  resolveProjectAccess,
  authorizeDelivery,
  now = () => new Date(),
  pdoBrowser = false,
}: RegisterTaskerWebSocketRoutesOptions): void {
  if (!resolveProjectAccess || !authorizeDelivery) {
    throw new TypeError(
      "Tasker WebSocket requires live project admission and delivery authorization.",
    );
  }
  app.use("/api/ws/:projectId", async (context, next) => {
    const cookieHeader = context.req.header("cookie") ?? "";
    const hasBrowserCookie = /(?:^|;\s*)lia_tasker_session=/.test(cookieHeader);
    const suppliedOrigin = context.req.header("origin");
    const requestOrigin = exactOrigin(suppliedOrigin);
    if (
      ((pdoBrowser || hasBrowserCookie) &&
        (!requestOrigin || !allowedOrigins.includes(requestOrigin))) ||
      (!hasBrowserCookie &&
        suppliedOrigin !== undefined &&
        (!requestOrigin || !allowedOrigins.includes(requestOrigin)))
    ) {
      return context.json({ error: "Tasker socket origin is not allowed." }, 403);
    }

    const session = await resolveTaskerSessionFromRequest(context, {
      sessionStore: sessionReader,
      now,
      pdoBrowser,
    });
    if (!session) {
      return context.json(
        { error: "Tasker session is invalid or expired." },
        401,
      );
    }
    let authorization: TaskerAuthorizationContext = {
      userId: session.userId,
      organizationPublicId: session.organizationPublicId,
      organizationInternalId: session.organizationInternalId,
      projectPublicId: session.projectPublicId,
      projectInternalId: session.projectInternalId,
      membershipRole: session.membershipRole,
      credentialId: session.credentialId,
      sessionExpiresAt: session.expiresAt,
    };
    if (context.req.param("projectId") !== authorization.projectPublicId) {
      return context.json(
        { error: "Tasker session does not match the requested project." },
        pdoBrowser ? 404 : 403,
      );
    }
    authorization = await resolveProjectAccess(authorization, "read");
    if (context.req.param("projectId") !== authorization.projectPublicId) {
      return context.json(
        { error: "Tasker session does not match the requested project." },
        pdoBrowser ? 404 : 403,
      );
    }
    context.set("taskerAuthorization", authorization);
    context.set("taskerSession", session);
    await next();
  });

  app.get(
    "/api/ws/:projectId",
    upgradeWebSocket((context) => {
      const authorization = context.get("taskerAuthorization");
      const session = context.get("taskerSession");
      const subscriptionScope = {
        organizationPublicId: authorization.organizationPublicId,
        projectPublicId: authorization.projectPublicId,
      };
      let removeConnection: (() => void) | null = null;
      return {
        onOpen(_event, socket) {
          removeConnection = hub.addConnection(subscriptionScope, socket, {
            userId: authorization.userId,
            expiresAt: session.expiresAt,
            now,
            authorizeDelivery: (deliver) =>
              authorizeDelivery(authorization, deliver),
          });
        },
        onMessage(event) {
          if (typeof event.data !== "string") return;
          try {
            const message = JSON.parse(event.data) as { type?: string };
            if (message.type === "ping") {
              // Receiving the donor keepalive is enough to keep the socket open.
            }
          } catch {
            // Ignore malformed client messages, matching the donor behavior.
          }
        },
        onClose() {
          removeConnection?.();
          removeConnection = null;
        },
      };
    }),
  );
}
