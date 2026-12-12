/**
 * Run by resilience.test.ts as a process of its own: a collab server that stops while it
 * holds a document it could not save. Nothing here calls process.exit, so the process
 * only ends if the stop left nothing running.
 *
 * Arguments: the stub Flask's URL, the collab secret, the document to edit.
 */
import { HocuspocusProvider } from "@hocuspocus/provider";
import * as Y from "yjs";

import { createServer } from "../src/server.ts";

const [backendUrl, collabSecret, documentName] = process.argv.slice(2) as [string, string, string];
const server = createServer({
  port: 0,
  backendUrl,
  collabSecret,
  debounce: 20,
  maxDebounce: 100,
  saveRetry: 40,
  saveRetryMax: 80,
  reauthInterval: 0,
  reauthTimeout: 200,
  shutdownGrace: 300,
  quiet: true,
  version: "test",
});
await server.listen();

const doc = new Y.Doc();
const provider = new HocuspocusProvider({
  url: `ws://127.0.0.1:${server.address.port}`,
  name: documentName,
  document: doc,
  token: "alice-token",
  onSynced: () => doc.getText("t").insert(0, "cannot be saved"),
});
// The server says so once the save has failed.
await new Promise<void>((resolve) => provider.on("stateless", () => resolve()));
provider.destroy();
console.log("unsaved: " + (await server.shutdown()).join(", "));
