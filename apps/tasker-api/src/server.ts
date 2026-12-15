import { serve } from "@hono/node-server";
import { once } from "node:events";
import type { AddressInfo } from "node:net";

import {
  prepareLiaTaskTls,
  type LiaTaskMaterialReader,
} from "./lia-task-tls.js";
import { createTaskerRuntime, TaskerRuntimeStartupError } from "./runtime.js";
import type { TaskerRuntimeConfig } from "./runtime-config.js";

type PrivateServer = ReturnType<
  Awaited<ReturnType<typeof prepareLiaTaskTls>>["createServer"]
>;

export const createTaskerServerCloser = (
  server: ReturnType<typeof serve>,
  runtime: Pick<
    ReturnType<typeof createTaskerRuntime>,
    "closeWebSockets" | "close"
  >,
  privateServer?: PrivateServer,
) => {
  let closing: Promise<void> | undefined;
  return (): Promise<void> => {
    closing ??= (async () => {
      // Stop HTTP admission before closing upgrades. Upgraded sockets must be
      // drained concurrently; awaiting HTTP close first deadlocks on them.
      privateServer?.stopAdmission();
      const httpClosed = new Promise<void>((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()));
      });
      const drains = await Promise.allSettled([
        httpClosed,
        runtime.closeWebSockets(),
        ...(privateServer
          ? [
              new Promise<void>((resolve, reject) => {
                privateServer.server.close((error) =>
                  error ? reject(error) : resolve(),
                );
              }),
              // A disconnected HTTP socket may already be closed while its command
              // is still committing. Keep the pool alive until that work settles.
              privateServer.drain(),
            ]
          : []),
      ]);
      const errors = drains.flatMap((drain) =>
        drain.status === "rejected" ? [drain.reason] : [],
      );
      // Keep the pool available to accepted HTTP work until both drains finish.
      try {
        await runtime.close();
      } catch (error) {
        errors.push(error);
      }
      if (errors.length)
        throw new AggregateError(errors, "Tasker shutdown failed");
    })();
    return closing;
  };
};

export const startTaskerServer = async (
  config: TaskerRuntimeConfig,
  listeningListener?: (address: AddressInfo) => void,
  readPrivateMaterial?: LiaTaskMaterialReader,
) => {
  const privateTransport = config.privateTasks
    ? await prepareLiaTaskTls(config.privateTasks, readPrivateMaterial)
    : undefined;
  let runtime: ReturnType<typeof createTaskerRuntime> | undefined;
  let server: ReturnType<typeof serve> | undefined;
  let privateServer: PrivateServer | undefined;
  try {
    runtime = createTaskerRuntime(config);
    server = serve({
      fetch: runtime.app.fetch,
      hostname: config.hostname ?? "0.0.0.0",
      port: config.port,
    });
    const ready = [once(server, "listening")];
    runtime.injectWebSocket(server);
    if (privateTransport && config.privateTasks) {
      privateServer = privateTransport.createServer(runtime.executeNativeTask, runtime.nativeTaskTelemetry);
      ready.push(once(privateServer.server, "listening"));
      privateServer.server.listen(
        config.privateTasks.port,
        config.privateTasks.bindAddress ?? "127.0.0.1",
      );
    }
    await Promise.all(ready);
    const close = createTaskerServerCloser(server, runtime, privateServer);
    listeningListener?.(server.address() as AddressInfo);
    return { server, privateServer: privateServer?.server, close };
  } catch (error) {
    try {
      if (server && runtime)
        await createTaskerServerCloser(server, runtime, privateServer)();
      else if (runtime) await runtime.close();
      else if (error instanceof TaskerRuntimeStartupError) await error.cleanup;
    } catch {
      /* All drains and cleanup were attempted; retain a safe startup error. */
    }
    throw new Error("Tasker listener startup failed");
  }
};
