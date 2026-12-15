import { readTaskerRuntimeConfig } from "./runtime-config.js";
import { startTaskerServer } from "./server.js";

const config = readTaskerRuntimeConfig();
const running = await startTaskerServer(config, (address) => {
  console.info(`[lia-tasker] listening on ${address.address}:${address.port}`);
});

let closing: Promise<void> | null = null;
const shutdown = (signal: NodeJS.Signals) => {
  if (closing) return;
  console.info(`[lia-tasker] received ${signal}; shutting down`);
  closing = running.close().catch((error: unknown) => {
    console.error("[lia-tasker] shutdown failed", error);
    process.exitCode = 1;
  });
};

process.once("SIGINT", shutdown);
process.once("SIGTERM", shutdown);
