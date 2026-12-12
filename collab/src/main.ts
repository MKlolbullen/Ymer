import { loadConfig } from "./config.ts";
import { createServer } from "./server.ts";

try {
  process.loadEnvFile(new URL("../../.env", import.meta.url));
} catch {
  // No .env file: rely on the real environment.
}

const config = loadConfig();
const server = createServer(config);
await server.listen();
console.log(`ymer-collab listening on :${config.port}, backend ${config.backendUrl}`);

let stopping = false;
async function stop(signal: string): Promise<void> {
  if (stopping) return;
  stopping = true;
  const unsaved = await server.shutdown();
  if (unsaved.length === 0) process.exit(0);
  // These edits were acknowledged to the clients but never reached Flask. Each client
  // still has them and sends them again when it reconnects.
  console.error(`ymer-collab: stopped on ${signal} with ${unsaved.length} unsaved document(s): ${unsaved.join(", ")}`);
  process.exit(1);
}
for (const signal of ["SIGINT", "SIGQUIT", "SIGTERM"] as const) process.on(signal, () => void stop(signal));
