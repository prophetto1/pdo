// @ts-nocheck
import { useTaskerClient } from "../../adapters/tasker-client-context";
import { useNativeTaskSurface } from "../../adapters/native-task-context";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { authClient } from "@/lib/auth-client";
import { projectTaskQueryKey } from "../lib/project-task-query";
import {
  decodeTaskerSocketMessage,
  getWsUrl,
} from "../lib/project-task-websocket";

const BASE_DELAY = 1000; // 1 second
const MAX_RETRY_DELAY_MS = 30_000;

// Cloudflare closes idle WebSocket connections after 100 seconds of no traffic.
// We send a lightweight ping every 30 seconds to keep the connection alive.
const WS_PING_INTERVAL_MS = 30_000;

export function useProjectWebSocket(projectId: string) {
  const taskerClient = useTaskerClient();
  const scope = taskerClient.scope;
  const native = useNativeTaskSurface();
  const queryClient = useQueryClient();
  const { data: session } = authClient.useSession();
  const wsRef = useRef<WebSocket | null>(null);
  const retriesRef = useRef(0);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pingIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (!projectId || projectId !== scope.projectPublicId || !session?.user?.id) return;
    let url: string;
    try {
      url = getWsUrl(projectId, taskerClient);
    } catch {
      // A native-only host can mount with the compatibility service unconfigured.
      return;
    }

    let disposed = false;
    retriesRef.current = 0;

    const refresh = () => {
      if (disposed || (native && !native.isCurrent())) return;
      native?.refreshReads();
      void queryClient.invalidateQueries({ exact: true, queryKey: projectTaskQueryKey(scope) });
    };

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
      void taskerClient.withSocketSession(
          () =>
            new Promise<void>((resolve, reject) => {
              if (disposed) {
                resolve();
                return;
              }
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
                if (disposed || wsRef.current !== ws) {
                  ws.close();
                  resolve();
                  return;
                }
                retriesRef.current = 0; // Reset retries on successful connection
                refresh();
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
                if (disposed || wsRef.current !== ws) return;
                const message = decodeTaskerSocketMessage(event.data, scope);
                if (message) refresh();
              };

              ws.onerror = () => ws.close();
              ws.onclose = () => {
                clearTimeout(handshakeTimeout);
                if (!opened) {
                  reject(new Error("Tasker WebSocket handshake failed."));
                }
                if (disposed || wsRef.current !== ws) return;
                clearPing();
                wsRef.current = null;
                taskerClient.invalidateSocketSession();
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
        timeoutRef.current = null;
      }
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [
    projectId,
    native,
    session?.user?.id,
    queryClient,
    scope,
    taskerClient,
  ]);
}
