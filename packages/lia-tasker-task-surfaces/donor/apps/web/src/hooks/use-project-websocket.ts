// @ts-nocheck
import {
  invalidateTaskerSocketSession,
  windowId,
  withTaskerSocketSession,
} from "@kaneo/libs";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { getApiUrl } from "@/fetchers/get-api-url";
import { authClient } from "@/lib/auth-client";

export function getWsUrl(projectId: string) {
  const base = getApiUrl("ws");
  const wsBase = base.replace(/^http/, "ws");
  return `${wsBase}/${encodeURIComponent(projectId)}?windowId=${encodeURIComponent(windowId)}`;
}

const BASE_DELAY = 1000; // 1 second
const MAX_RETRY_DELAY_MS = 30_000;

// Cloudflare closes idle WebSocket connections after 100 seconds of no traffic.
// We send a lightweight ping every 30 seconds to keep the connection alive.
const WS_PING_INTERVAL_MS = 30_000;

export function useProjectWebSocket(projectId: string) {
  const queryClient = useQueryClient();
  const { data: session } = authClient.useSession();
  const wsRef = useRef<WebSocket | null>(null);
  const retriesRef = useRef(0);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pingIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (!projectId || !session?.user?.id) return;

    let disposed = false;
    retriesRef.current = 0;

    function clearPing() {
      if (pingIntervalRef.current) {
        clearInterval(pingIntervalRef.current);
        pingIntervalRef.current = null;
      }
    }

    function scheduleReconnect() {
      if (disposed || timeoutRef.current) {
        return;
      }
      const delay = Math.min(
        BASE_DELAY * 2 ** Math.min(retriesRef.current, 5),
        MAX_RETRY_DELAY_MS,
      );
      retriesRef.current += 1;
      timeoutRef.current = setTimeout(() => {
        timeoutRef.current = null;
        connect();
      }, delay);
    }

    function connect() {
      void withTaskerSocketSession(
        () =>
          new Promise<void>((resolve, reject) => {
            if (disposed) {
              resolve();
              return;
            }
            const url = getWsUrl(projectId);
            const ws = new WebSocket(url);
            wsRef.current = ws;
            let opened = false;
            const handshakeTimeout = setTimeout(() => {
              if (opened) return;
              reject(new Error("Tasker WebSocket handshake timed out."));
              ws.close();
            }, 10_000);

            ws.onopen = () => {
              opened = true;
              clearTimeout(handshakeTimeout);
              retriesRef.current = 0; // Reset retries on successful connection
              // Start keepalive pings to prevent Cloudflare idle timeout (100s)
              clearPing();
              pingIntervalRef.current = setInterval(() => {
                if (ws.readyState === WebSocket.OPEN) {
                  ws.send(JSON.stringify({ type: "ping" }));
                }
              }, WS_PING_INTERVAL_MS);
              resolve();
            };

            ws.onmessage = (event) => {
              try {
                const message = JSON.parse(event.data);
                if (
                  message.type === "TASK_UPDATED" ||
                  message.type === "TASK_CREATED" ||
                  message.type === "TASK_DELETED" ||
                  message.type === "TASK_LABEL_UPDATED" ||
                  message.type === "TASK_MOVED" ||
                  message.type === "TASK_RELATION_UPDATED" ||
                  message.type === "COMMENT_UPDATED"
                ) {
                  queryClient.invalidateQueries({
                    queryKey: ["tasks", message.projectId],
                  });

                  if (message.type === "TASK_RELATION_UPDATED") {
                    if (message.sourceTaskId) {
                      queryClient.invalidateQueries({
                        queryKey: ["task", message.sourceTaskId],
                      });
                      queryClient.invalidateQueries({
                        queryKey: ["task-relations", message.sourceTaskId],
                      });
                    }
                    if (message.targetTaskId) {
                      queryClient.invalidateQueries({
                        queryKey: ["task", message.targetTaskId],
                      });
                      queryClient.invalidateQueries({
                        queryKey: ["task-relations", message.targetTaskId],
                      });
                    }
                    if (!message.sourceTaskId && !message.targetTaskId) {
                      queryClient.invalidateQueries({
                        queryKey: ["task-relations"],
                      });
                    }
                  } else {
                    queryClient.invalidateQueries({
                      queryKey: ["task", message.taskId],
                    });
                  }

                  if (message.type === "TASK_LABEL_UPDATED") {
                    queryClient.invalidateQueries({
                      queryKey: ["labels", message.taskId],
                    });
                  }

                  if (message.type === "COMMENT_UPDATED") {
                    queryClient.invalidateQueries({
                      queryKey: ["activities", message.taskId],
                    });
                    queryClient.invalidateQueries({
                      queryKey: ["comments", message.taskId],
                    });
                  }
                }
              } catch {
                // Ignore malformed messages
              }
            };

            ws.onerror = () => ws.close();
            ws.onclose = () => {
              clearTimeout(handshakeTimeout);
              clearPing();
              wsRef.current = null;
              if (!opened) {
                reject(new Error("Tasker WebSocket handshake failed."));
              }
              invalidateTaskerSocketSession();
              scheduleReconnect();
            };
          }),
      ).catch(() => scheduleReconnect());
    }
    connect();

    return () => {
      disposed = true;
      retriesRef.current = 0;
      clearPing();
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
      wsRef.current?.close();
    };
  }, [projectId, session?.user?.id, queryClient]);
}
