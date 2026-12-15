// @ts-nocheck
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { authClient } from "@/lib/auth-client";
import { windowId } from "../../adapters/tasker-client";
import { useTaskerClient } from "../../adapters/tasker-client-context";

export function getUserWsUrl(taskerClient: ReturnType<typeof useTaskerClient>) {
  if (!taskerClient.scope.organizationPublicId || !taskerClient.scope.projectPublicId) {
    throw new Error("Tasker user WebSocket scope is incomplete.");
  }
  const base = taskerClient.getApiUrl("ws");
  const wsBase = base.replace(/^http/, "ws");
  return `${wsBase}/user?windowId=${encodeURIComponent(windowId)}`;
}

const MAX_RETRIES = 5;
const BASE_DELAY = 1000;
const WS_PING_INTERVAL_MS = 30_000;

export function useUserWebSocket() {
  const taskerClient = useTaskerClient();
  const queryClient = useQueryClient();
  const { data: session } = authClient.useSession();
  const wsRef = useRef<WebSocket | null>(null);
  const retriesRef = useRef(0);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pingIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (!session?.user?.id) return;
    let disposed = false;
    retriesRef.current = 0;

    function clearPing() {
      if (pingIntervalRef.current) {
        clearInterval(pingIntervalRef.current);
        pingIntervalRef.current = null;
      }
    }

    function scheduleReconnect() {
      if (disposed || retriesRef.current >= MAX_RETRIES) return;
      const delay = BASE_DELAY * 2 ** retriesRef.current;
      retriesRef.current += 1;
      timeoutRef.current = setTimeout(connect, delay);
    }

    function connect() {
      void taskerClient
        .withSocketSession(
          () =>
            new Promise<void>((resolve, reject) => {
              if (disposed) return resolve();
              const ws = new WebSocket(getUserWsUrl(taskerClient));
              wsRef.current = ws;
              let opened = false;

              ws.onopen = () => {
                opened = true;
                retriesRef.current = 0;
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
                  const message = JSON.parse(event.data as string) as {
                    type?: unknown;
                    projectId?: unknown;
                  };
                  if (
                    message.type === "NOTIFICATION_CREATED" &&
                    message.projectId === taskerClient.scope.projectPublicId
                  ) {
                    void queryClient.invalidateQueries({
                      queryKey: ["notifications"],
                    });
                  }
                } catch {
                  // Ignore malformed messages.
                }
              };

              ws.onerror = () => ws.close();
              ws.onclose = () => {
                clearPing();
                wsRef.current = null;
                if (!opened) reject(new Error("Tasker user WebSocket handshake failed."));
                taskerClient.invalidateSocketSession();
                scheduleReconnect();
              };
            }),
        )
        .catch(scheduleReconnect);
    }

    connect();
    return () => {
      disposed = true;
      retriesRef.current = MAX_RETRIES;
      clearPing();
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
      wsRef.current?.close();
    };
  }, [queryClient, session?.user?.id, taskerClient]);
}
