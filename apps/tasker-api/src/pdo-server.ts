import { readPdoTaskerConfig } from "./pdo-host.js";
import { startTaskerServer } from "./server.js";

try {
  const { close } = await startTaskerServer(readPdoTaskerConfig(process.env), ({ port }) => {
    console.info(`PDO Tasker is listening on port ${port}.`);
  });
  for (const signal of ["SIGINT", "SIGTERM"] as const) {
    process.once(signal, () => {
      void close().catch(() => {
        console.error("PDO Tasker shutdown failed.");
        process.exitCode = 1;
      });
    });
  }
} catch {
  console.error("PDO Tasker startup failed. Check its runtime configuration.");
  process.exitCode = 1;
}
