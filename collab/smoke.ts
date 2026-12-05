/** End-to-end test against a disposable running release bundle, through its public proxy. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { HocuspocusProvider } from "@hocuspocus/provider";
import * as Y from "yjs";

type State = { url: string; first: string; second: string; workspace: string; page: string; row_path: string; detail_prop: string; notes: string };
const state: State = JSON.parse(readFileSync(0, "utf8"));
const ws = state.url.replace(/^http/, "ws") + "/collab";
const root = "/workspaces/" + state.workspace;
const clients: { provider: HocuspocusProvider; doc: Y.Doc }[] = [];
const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
async function api(path: string, token: string, method = "GET", body?: unknown) {
  const response = await fetch(state.url + "/api" + path, {
    method,
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(10_000),
  });
  assert.ok(response.ok, "API request failed: HTTP " + response.status);
  return response.status === 204 ? null : response.json();
}
async function until(check: () => boolean, description: string, timeout = 15_000) {
  const start = Date.now();
  while (!check()) {
    assert.ok(Date.now() - start < timeout, description);
    await delay(50);
  }
}
async function connect(access: string, name: string) {
  const doc = new Y.Doc();
  let synced = false;
  let denied = false;
  const provider = new HocuspocusProvider({
    url: ws,
    name,
    document: doc,
    token: async () => (await api("/auth/collab-token", access, "POST")).token,
    onSynced: () => { synced = true; },
    onAuthenticationFailed: () => { denied = true; },
  });
  const client = { provider, doc };
  clients.push(client);
  await until(() => synced || denied, "WebSocket synchronization timed out");
  assert.ok(synced && !denied, "WebSocket authorization denied");
  return client;
}
function append(doc: Y.Doc, message: string) {
  const paragraph = new Y.XmlElement("paragraph");
  const text = new Y.XmlText();
  text.insert(0, message);
  paragraph.insert(0, [text]);
  doc.getXmlFragment("default").push([paragraph]);
}
function text(doc: Y.Doc) { return doc.getXmlFragment("default").toString(); }

try {
  const a = await connect(state.first, state.notes);
  const b = await connect(state.second, state.notes);
  append(a.doc, "First owner");
  append(b.doc, "Second owner");
  await until(() => [a.doc, b.doc].every((doc) => text(doc).includes("First owner") && text(doc).includes("Second owner")), "two-owner document edits did not converge");
  assert.equal(text(a.doc), text(b.doc));

  // Poll the snapshot endpoint until the real collaboration debounce has committed.
  let saved = false;
  const end = Date.now() + 15_000;
  while (!saved && Date.now() < end) {
    const result = await api(root + "/pages/" + state.notes + "/public-share", state.first, "POST");
    saved = result.share.content.includes("First owner") && result.share.content.includes("Second owner");
    await delay(250);
  }
  assert.ok(saved, "collaborative document was not persisted");
  await api(root + "/pages/" + state.notes + "/public-share", state.first, "DELETE");
  a.provider.destroy();
  b.provider.destroy();
  const c = await connect(state.second, state.notes);
  assert.ok(text(c.doc).includes("First owner") && text(c.doc).includes("Second owner"), "fresh client lost persisted content");

  const room = await connect(state.second, "workspace-events:" + state.workspace);
  let notices = 0;
  room.provider.on("stateless", ({ payload }: { payload: string }) => {
    if (payload === '{"type":"database-changed"}') notices++;
  });
  const started = Date.now();
  await api(state.row_path, state.first, "PATCH", { values: { [state.detail_prop]: "Live event" } });
  await until(() => notices > 0, "committed database change was not delivered", 5000);
  const latency = Date.now() - started;
  const row = await api(state.row_path, state.second);
  assert.equal(row.row.values[state.detail_prop], "Live event");
  await api(state.row_path, state.first, "PATCH", { values: { [state.detail_prop]: "Owner B" } });
  console.log("smoke: real WebSocket convergence, persisted document and database event passed (" + latency + " ms mutation-to-notice observation)");
} finally {
  for (const { provider, doc } of clients.reverse()) {
    provider.destroy();
    doc.destroy();
  }
}
