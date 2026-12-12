/**
 * What the collab service does when Flask misbehaves or access changes: failed saves,
 * failed permission checks, and access taken away while a document is open. Same setup
 * as server.test.ts, with a stub Flask whose answers each test can change.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer as createHttpServer, type IncomingMessage, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { after, afterEach, before, beforeEach, test } from "node:test";
import { format } from "node:util";

import { HocuspocusProvider } from "@hocuspocus/provider";
import * as Y from "yjs";

import { Backend, MAX_TOKEN_LENGTH } from "../src/backend.ts";
import type { Config } from "../src/config.ts";
import { createServer } from "../src/server.ts";

const SECRET = "test-secret";
const DOC = "6f1c8a40-0000-4000-8000-00000000000a";
const WORKSPACE = "6f1c8a40-0000-4000-8000-00000000000b";
const ROOM = "workspace-events:" + WORKSPACE;

type User = { id: string; display_name: string; read_only: boolean; role: string };
const flask = {
  /** Who each token belongs to. Remove an entry and Flask answers 404 for it. */
  users: new Map<string, User>(),
  /** Status for /authorize before the user lookup; 200 means "look the user up". */
  authorizeStatus: 200,
  /** Answer this many /authorize calls with a 500 first. */
  authorizeFailures: 0,
  authorizeCalls: 0,
  /** When each /authorize call arrived, and the longest token any of them carried. */
  authorizeTimes: [] as number[],
  longestToken: 0,
  /** Flask is not running: every request is cut off without an answer. */
  down: false,
  /** Requests for a document cut off that way (the service's "does Flask answer" probe). */
  cutOff: 0,
  getStatus: 200,
  putStatus: 204,
  /** A status for the PUT of one document, in place of `putStatus`. */
  putStatusFor: new Map<string, number>(),
  /** Milliseconds Flask takes to answer a PUT. */
  putDelay: 0,
  /** Every PUT: the HTTP status it got and the text of the stored document. */
  puts: [] as { doc: string; status: number; text: string; userId: string | undefined; at: number }[],
  stored: new Map<string, Uint8Array>(),
};

let http: Server;
let backendUrl: string;
const servers: ReturnType<typeof createServer>[] = [];

async function body(req: IncomingMessage): Promise<Buffer> {
  const chunks: Buffer[] = [];
  for await (const chunk of req) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks);
}

function textOf(state: Uint8Array): string {
  const doc = new Y.Doc();
  Y.applyUpdate(doc, state);
  return doc.getText("t").toString();
}

before(async () => {
  http = createHttpServer(async (req, res) => {
    const url = req.url ?? "";
    if (url === "/internal/collab/authorize") {
      flask.authorizeCalls += 1;
      flask.authorizeTimes.push(Date.now());
      if (flask.down) return req.socket.destroy();
      const { token } = JSON.parse((await body(req)).toString());
      flask.longestToken = Math.max(flask.longestToken, token.length);
      if (flask.authorizeFailures > 0) {
        flask.authorizeFailures -= 1;
        return res.writeHead(500).end();
      }
      if (flask.authorizeStatus !== 200) return res.writeHead(flask.authorizeStatus).end();
      const user = flask.users.get(token);
      if (!user) return res.writeHead(404).end();
      res.writeHead(200, { "Content-Type": "application/json" });
      return res.end(
        JSON.stringify({ user: { id: user.id, display_name: user.display_name }, role: user.role, read_only: user.read_only }),
      );
    }
    if (flask.down) {
      flask.cutOff += 1;
      return req.socket.destroy();
    }
    const match = url.match(/^\/internal\/collab\/documents\/(.+)$/);
    if (match) {
      const name = decodeURIComponent(match[1]!);
      if (req.method === "PUT") {
        const state = new Uint8Array(await body(req));
        const status = flask.putStatusFor.get(name) ?? flask.putStatus;
        const userId = req.headers["x-ymer-user-id"] as string | undefined;
        flask.puts.push({ doc: name, status, text: textOf(state), userId, at: Date.now() });
        if (flask.putDelay > 0) await sleep(flask.putDelay);
        if (status === 204) flask.stored.set(name, state);
        return res.writeHead(status).end();
      }
      if (flask.getStatus !== 200) return res.writeHead(flask.getStatus).end();
      const state = flask.stored.get(name);
      if (!state) return res.writeHead(204).end();
      res.writeHead(200, { "Content-Type": "application/octet-stream" });
      return res.end(Buffer.from(state));
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((resolve) => http.listen(0, resolve));
  backendUrl = `http://127.0.0.1:${(http.address() as AddressInfo).port}`;
});

beforeEach(() => {
  flask.users = new Map([
    ["alice-token", { id: "a1", display_name: "Alice", read_only: false, role: "editor" }],
    ["bob-token", { id: "b2", display_name: "Bob", read_only: false, role: "owner" }],
  ]);
  flask.authorizeStatus = 200;
  flask.authorizeFailures = 0;
  flask.authorizeCalls = 0;
  flask.authorizeTimes = [];
  flask.longestToken = 0;
  flask.down = false;
  flask.cutOff = 0;
  flask.getStatus = 200;
  flask.putStatus = 204;
  flask.putStatusFor.clear();
  flask.putDelay = 0;
  flask.puts = [];
  flask.stored.clear();
});

// A test that fails half-way must not leave a client behind that keeps reconnecting:
// the run would never end and CI would show a timeout instead of the failed test.
const clients: Client[] = [];
afterEach(() => {
  for (const client of clients.splice(0)) client.provider.destroy();
});

after(async () => {
  for (const server of servers) await server.shutdown(500);
  await new Promise((resolve) => http.close(resolve));
});

/** A collab server of its own, so one test's unsaved documents cannot leak into the next. */
async function start(overrides: Partial<Config> = {}) {
  const config: Config = {
    port: 0,
    backendUrl,
    collabSecret: SECRET,
    debounce: 20,
    maxDebounce: 100,
    saveRetry: 40,
    saveRetryMax: 80,
    // Off unless a test asks for it, so no test is disturbed by a re-check.
    reauthInterval: 0,
    reauthTimeout: 200,
    shutdownGrace: 500,
    quiet: true,
    version: "test",
    ...overrides,
  };
  const server = createServer(config, new Backend(config.backendUrl, config.collabSecret, [10, 20]));
  await server.listen();
  servers.push(server);
  const port = server.address.port;
  return { server, ws: `ws://127.0.0.1:${port}`, http: `http://127.0.0.1:${port}` };
}

type Client = {
  provider: HocuspocusProvider;
  doc: Y.Doc;
  failures: string[];
  statuses: string[];
  scopes: string[];
  notices: string[];
};

/** Connect and wait until the document is synced or the server refused. */
function connect(ws: string, token: string | (() => Promise<string>), name = DOC): Promise<Client> {
  return new Promise((resolve) => {
    const doc = new Y.Doc();
    const client: Client = { provider: null as unknown as HocuspocusProvider, doc, failures: [], statuses: [], scopes: [], notices: [] };
    clients.push(client);
    client.provider = new HocuspocusProvider({
      url: ws,
      name,
      document: doc,
      token,
      onStatus: ({ status }) => client.statuses.push(status),
      onAuthenticated: ({ scope }) => client.scopes.push(scope),
      onStateless: ({ payload }) => client.notices.push(payload),
      onSynced: () => resolve(client),
      onAuthenticationFailed: ({ reason }) => {
        client.failures.push(reason);
        resolve(client);
      },
    });
  });
}

async function until(check: () => boolean, what: string, ms = 3000): Promise<void> {
  const start = Date.now();
  while (!check()) {
    if (Date.now() - start > ms) throw new Error("timed out waiting for " + what);
    await new Promise((r) => setTimeout(r, 10));
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function gauge(base: string, name: string): Promise<number> {
  const text = await (await fetch(base + "/metrics")).text();
  const line = text.split("\n").find((l) => l.startsWith(name + " "));
  assert.ok(line, `${name} is missing from /metrics`);
  return Number(line.split(" ")[1]);
}

// --- Saves -----------------------------------------------------------------------------

test("an edit made while Flask cannot save is kept and saved once Flask is back", async () => {
  const { server, ws, http: base } = await start();
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 502;
  alice.doc.getText("t").insert(0, "written during the outage");
  await until(() => flask.puts.some((p) => p.status === 502), "the failed save");

  // The last client leaves while the save is still failing.
  alice.provider.destroy();
  await until(() => server.hocuspocus.getConnectionsCount() === 0, "the client to leave");
  await sleep(100);
  assert.equal(server.hocuspocus.getDocumentsCount(), 1, "the unsaved document must stay loaded");
  assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 1);
  assert.ok(flask.puts.filter((p) => p.status === 502).length >= 2, "the save is retried while Flask is down");

  flask.putStatus = 204;
  await until(() => flask.stored.has(DOC), "the save after recovery");
  assert.equal(textOf(flask.stored.get(DOC)!), "written during the outage");
  assert.equal(flask.puts.at(-1)!.userId, "a1");
  await until(() => server.hocuspocus.getDocumentsCount() === 0, "the saved document to unload");
  assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 0);

  // Nothing keeps retrying once the document is saved.
  const attempts = flask.puts.length;
  await sleep(200);
  assert.equal(flask.puts.length, attempts);

  const later = await connect(ws, "bob-token");
  assert.equal(later.doc.getText("t").toString(), "written during the outage");
  later.provider.destroy();
});

test("a save that first fails when the last client leaves is retried as well", async () => {
  // Nothing was saved while the client was there: the save runs because it leaves.
  const { server, ws } = await start({ debounce: 5000, maxDebounce: 10_000 });
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 502;
  alice.doc.getText("t").insert(0, "typed just before closing the tab");
  await until(() => !alice.provider.hasUnsyncedChanges, "the edit to reach the server");
  assert.equal(flask.puts.length, 0);
  alice.provider.destroy();
  await until(() => flask.puts.length >= 2, "the save to be retried");
  assert.equal(server.hocuspocus.getDocumentsCount(), 1, "the unsaved document must stay loaded");

  flask.putStatus = 204;
  await until(() => flask.stored.has(DOC), "the save after recovery");
  assert.equal(textOf(flask.stored.get(DOC)!), "typed just before closing the tab");
  await until(() => server.hocuspocus.getDocumentsCount() === 0, "the saved document to unload");
});

test("a retried save carries edits made after the first failure", async () => {
  const { ws } = await start({ saveRetry: 150, saveRetryMax: 150 });
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 500;
  alice.doc.getText("t").insert(0, "one");
  await until(() => flask.puts.length > 0, "the failed save");
  alice.doc.getText("t").insert(3, " two");
  flask.putStatus = 204;
  await until(() => flask.stored.has(DOC) && textOf(flask.stored.get(DOC)!) === "one two", "both edits to be saved");
  alice.provider.destroy();
});

test("everyone on a document is told when its save fails and when it works again", async () => {
  const { ws } = await start();
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 502;
  alice.doc.getText("t").insert(0, "x");
  await until(() => alice.notices.length > 0, "the notice");
  const bob = await connect(ws, "bob-token"); // opens the page during the outage
  await until(() => bob.notices.length > 0, "the notice for a newcomer");
  await sleep(150); // several more failed attempts: no repeated notices
  flask.putStatus = 204;
  await until(() => alice.notices.length > 1 && bob.notices.length > 1, "the all-clear");
  assert.deepEqual(alice.notices, ['{"type":"save-failed"}', '{"type":"save-recovered"}']);
  assert.deepEqual(bob.notices, ['{"type":"save-failed"}', '{"type":"save-recovered"}']);
  alice.provider.destroy();
  bob.provider.destroy();
});

test("a page that Flask says is gone is dropped instead of being retried for ever", async () => {
  const { server, ws } = await start();
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 404;
  alice.doc.getText("t").insert(0, "the page was deleted meanwhile");
  await until(() => flask.puts.length > 0, "the refused save");
  alice.provider.destroy();
  await until(() => server.hocuspocus.getDocumentsCount() === 0, "the document to unload");
  const attempts = flask.puts.length;
  await sleep(200);
  assert.equal(flask.puts.length, attempts, "no retries for a page that no longer exists");
});

test("when a page whose save was failing turns out to be gone, those still on it are told the wait is over", async () => {
  const { server, ws, http: base } = await start();
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 502;
  alice.doc.getText("t").insert(0, "written during the outage");
  await until(() => alice.notices.includes('{"type":"save-failed"}'), "the notice");

  // Someone deletes the page before a save works. There is nothing left to wait for, so
  // the app must not go on saying that the server cannot save right now.
  flask.putStatus = 404;
  await until(() => alice.notices.length > 1, "the notice that it is over");
  assert.deepEqual(alice.notices, ['{"type":"save-failed"}', '{"type":"save-recovered"}']);
  assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 0);
  const attempts = flask.puts.length;
  await sleep(200);
  assert.equal(flask.puts.length, attempts, "no retries for a page that no longer exists");
  alice.provider.destroy();
  await until(() => server.hocuspocus.getDocumentsCount() === 0, "the document to unload");
});

for (const status of [400, 401, 413]) {
  test(`a save Flask refuses with ${status} is not repeated at the pace of an outage, and the document is kept`, async () => {
    // An outage would be retried after 20, 40, 80 and 100 ms; a refusal only after a second.
    const { server, ws, http: base } = await start({ saveRetry: 20, saveRetryMax: 100 });
    const errors: string[] = [];
    const logged = console.error;
    console.error = (...args: unknown[]) => void errors.push(args.join(" "));
    try {
      const alice = await connect(ws, "alice-token");
      flask.putStatus = status;
      alice.doc.getText("t").insert(0, "one");
      await until(() => flask.puts.length > 0, "the refused save");
      await until(() => alice.notices.includes('{"type":"save-failed"}'), "the notice");
      await sleep(250);
      assert.equal(flask.puts.length, 1, "the same bytes are not sent again");

      // A change is a reason to try again, and so is the last client leaving.
      alice.doc.getText("t").insert(3, " two");
      await until(() => flask.puts.length === 2, "the save after a change");
      alice.provider.destroy();
      await until(() => server.hocuspocus.getConnectionsCount() === 0, "the client to leave");
      await sleep(250);
      assert.ok(flask.puts.length <= 3, `${flask.puts.length} saves`);
      assert.equal(server.hocuspocus.getDocumentsCount(), 1, "the unsaved document must stay loaded");
      assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 1);
      const refusals = errors.filter((line) => line.includes("refuses to store"));
      assert.equal(refusals.length, 1, "said once, not on every attempt");
      assert.match(refusals[0]!, new RegExp(`${DOC} \\(HTTP ${status}\\)`));

      // Stopping tries once more, which works if the cause is gone by then.
      flask.putStatus = 204;
      assert.deepEqual(await server.shutdown(1000), []);
      assert.equal(textOf(flask.stored.get(DOC)!), "one two");
    } finally {
      console.error = logged;
    }
  });
}

test("a refused save is tried again by itself now and then, so it is saved once the cause is fixed", async () => {
  // A wrong collab secret (401) says nothing about the document. Once it is put right
  // the document must be saved without anyone having to edit it again.
  const { server, ws, http: base } = await start({ saveRetry: 20, saveRetryMax: 30 });
  const errors: string[] = [];
  const logged = console.error;
  console.error = (...args: unknown[]) => void errors.push(args.join(" "));
  try {
    const alice = await connect(ws, "alice-token");
    flask.putStatus = 401;
    alice.doc.getText("t").insert(0, "written while the secret was wrong");
    await until(() => flask.puts.length > 0, "the refused save");
    alice.provider.destroy();
    await until(() => server.hocuspocus.getConnectionsCount() === 0, "the client to leave");

    // Ten times the longest pause of an outage: 300 ms here, where an outage would be
    // retried every 30 ms.
    const before = flask.puts.length;
    await until(() => flask.puts.length >= before + 2, "two slow retries");
    const pause = flask.puts[before + 1]!.at - flask.puts[before]!.at;
    assert.ok(pause >= 250, `retried after ${pause} ms`);
    assert.equal(errors.filter((line) => line.includes("refuses to store")).length, 1, "said once, not on every attempt");
    assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 1);

    flask.putStatus = 204;
    await until(() => flask.stored.has(DOC), "the save after the cause is fixed");
    assert.equal(textOf(flask.stored.get(DOC)!), "written while the secret was wrong");
    await until(() => server.hocuspocus.getDocumentsCount() === 0, "the saved document to unload");
    assert.equal(await gauge(base, "ymer_collab_unsaved_documents"), 0);
    const attempts = flask.puts.length;
    await sleep(400);
    assert.equal(flask.puts.length, attempts, "nothing is retried once the document is saved");
  } finally {
    console.error = logged;
  }
});

test("a save Flask is too busy for is still repeated", async () => {
  const { ws } = await start();
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 429;
  alice.doc.getText("t").insert(0, "x");
  await until(() => flask.puts.length >= 3, "the save to be retried");
  flask.putStatus = 204;
  await until(() => flask.stored.has(DOC), "the save");
  alice.provider.destroy();
});

test("the pause before a retry varies, so documents that failed together are not sent together again", async () => {
  // Up to a fifth sooner, as Math.random decides: 0 is a fifth sooner, just under 1 not sooner at all.
  const { server, ws } = await start({ saveRetry: 2000, saveRetryMax: 2000 });
  const random = Math.random;
  const logged = console.error;
  console.error = () => {};
  try {
    Math.random = () => 0;
    const alice = await connect(ws, "alice-token");
    flask.putStatus = 502;
    alice.doc.getText("t").insert(0, "x");
    await until(() => flask.puts.length >= 2, "the retry", 5000);
    const pause = flask.puts[1]!.at - flask.puts[0]!.at;
    assert.ok(pause >= 1580 && pause < 1950, `retried after ${pause} ms`);
    // Do not leave the next retry to arrive in the middle of another test.
    flask.putStatus = 204;
    assert.deepEqual(await server.shutdown(1000), []);
  } finally {
    Math.random = random;
    console.error = logged;
  }
});

test("a save that keeps failing is logged in one line per attempt", async () => {
  // Hocuspocus logs whatever a failed save throws. With the error itself that was two
  // stack traces per document and attempt, for as long as an outage lasts.
  const { ws } = await start();
  const errors: string[] = [];
  const logged = console.error;
  console.error = (...args: unknown[]) => void errors.push(format(...args));
  try {
    const alice = await connect(ws, "alice-token");
    flask.putStatus = 502;
    alice.doc.getText("t").insert(0, "x");
    await until(() => flask.puts.length >= 2, "the save to be retried");
    // Flask not answering at all is reported with the reason the request failed.
    flask.down = true;
    await until(() => flask.cutOff >= 2, "two saves that got no answer");
    flask.down = false;
    flask.putStatus = 204;
    await until(() => flask.stored.has(DOC), "the save");
    alice.provider.destroy();

    const failures = errors.filter((line) => line.includes(DOC));
    assert.ok(failures.length >= 4, `${failures.length} lines`);
    for (const line of failures) assert.ok(!line.includes("\n"), line);
    assert.equal(errors.filter((line) => line.includes("    at ")).length, 0, "no stack traces");
    assert.ok(failures.some((line) => line.includes(`store ${DOC} failed: 502 (failed attempts in a row: 2)`)), failures.join(" | "));
    assert.ok(failures.some((line) => new RegExp(`store ${DOC} failed: fetch failed: \\w+`).test(line)), failures.join(" | "));
  } finally {
    console.error = logged;
  }
});

test("a page found to be gone only after its last editor left is unloaded too", async () => {
  // The save runs when the last client leaves; nobody is left whose leaving would unload it.
  const { server, ws } = await start({ debounce: 5000, maxDebounce: 10_000 });
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 404;
  alice.doc.getText("t").insert(0, "the page was deleted meanwhile");
  await until(() => !alice.provider.hasUnsyncedChanges, "the edit to reach the server");
  assert.equal(flask.puts.length, 0);
  alice.provider.destroy();
  await until(() => flask.puts.length > 0, "the refused save");
  await until(() => server.hocuspocus.getDocumentsCount() === 0, "the document to unload");
});

test("shutdown gives up after its grace period when a save keeps failing", async () => {
  const { server, ws } = await start({ shutdownGrace: 300 });
  const alice = await connect(ws, "alice-token");
  flask.putStatus = 503;
  alice.doc.getText("t").insert(0, "cannot be saved");
  await until(() => flask.puts.length > 0, "the failed save");
  const started = Date.now();
  const unsaved = await server.shutdown(300);
  assert.deepEqual(unsaved, [DOC]);
  assert.ok(Date.now() - started < 2000, "shutdown must not hang");
  alice.provider.destroy();
});

test("shutdown does not sit out its grace period for a document Flask refuses", async () => {
  const OTHER = "6f1c8a40-0000-4000-8000-00000000000c";
  const { server, ws } = await start({ debounce: 20, saveRetry: 20, saveRetryMax: 100 });
  const logged = console.error;
  console.error = () => {};
  try {
    const alice = await connect(ws, "alice-token");
    flask.putStatusFor.set(DOC, 413);
    alice.doc.getText("t").insert(0, "too large for Flask");
    await until(() => flask.puts.length === 1, "the refused save");
    // A second document, changed just now: the stop has to save it first.
    const bob = await connect(ws, "bob-token", OTHER);
    bob.doc.getText("t").insert(0, "saved on the way out");
    await until(() => !bob.provider.hasUnsyncedChanges, "the edit to reach the server");

    const started = Date.now();
    const unsaved = await server.shutdown(5000);
    assert.deepEqual(unsaved, [DOC]);
    assert.ok(Date.now() - started < 2000, `shutdown took ${Date.now() - started} ms`);
    assert.equal(textOf(flask.stored.get(OTHER)!), "saved on the way out");
    // One more attempt at the stop, as promised, and no more.
    assert.equal(flask.puts.filter((put) => put.doc === DOC).length, 2);
  } finally {
    console.error = logged;
  }
});

test("a save still on its way when the stop begins does not count as the attempt at the stop", async () => {
  const { server, ws } = await start({ saveRetry: 20, saveRetryMax: 100 });
  const logged = console.error;
  console.error = () => {};
  try {
    const alice = await connect(ws, "alice-token");
    flask.putStatus = 413;
    flask.putDelay = 300;
    alice.doc.getText("t").insert(0, "too large for Flask");
    await until(() => flask.puts.length === 1, "the save to reach Flask");

    const started = Date.now();
    assert.deepEqual(await server.shutdown(5000), [DOC]);
    assert.ok(Date.now() - started < 2000, `shutdown took ${Date.now() - started} ms`);
    assert.equal(flask.puts.length, 2);
  } finally {
    console.error = logged;
  }
});

test("shutdown saves what it can and reports nothing left", async () => {
  const { server, ws } = await start({ debounce: 5000, maxDebounce: 10000 });
  const alice = await connect(ws, "alice-token");
  alice.doc.getText("t").insert(0, "saved on the way out");
  await sleep(50);
  assert.deepEqual(await server.shutdown(2000), []);
  assert.equal(textOf(flask.stored.get(DOC)!), "saved on the way out");
  alice.provider.destroy();
});

test("the service exits on SIGTERM even when a document cannot be saved", async () => {
  const probe = createHttpServer();
  await new Promise<void>((resolve) => probe.listen(0, resolve));
  const port = (probe.address() as AddressInfo).port;
  await new Promise((resolve) => probe.close(resolve));

  const child = spawn(process.execPath, [new URL("../src/main.ts", import.meta.url).pathname], {
    env: {
      ...process.env,
      YMER_ENV: "test",
      YMER_COLLAB_PORT: String(port),
      YMER_COLLAB_BACKEND_URL: backendUrl,
      YMER_COLLAB_SECRET: SECRET,
      YMER_COLLAB_DEBOUNCE_MS: "20",
      YMER_COLLAB_SHUTDOWN_GRACE_MS: "300",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", (chunk) => (output += chunk));
  child.stderr.on("data", (chunk) => (output += chunk));
  const exited = new Promise<number | null>((resolve) => child.on("exit", (code) => resolve(code)));
  try {
    await until(() => output.includes("listening"), "the service to start", 10_000);
    const alice = await connect(`ws://127.0.0.1:${port}`, "alice-token");
    flask.putStatus = 503;
    alice.doc.getText("t").insert(0, "cannot be saved");
    await until(() => flask.puts.length > 0, "the failed save");

    child.kill("SIGTERM");
    const code = await Promise.race([exited, sleep(5000).then(() => "still running")]);
    assert.equal(code, 1, "it must exit, with an error status because a document was left unsaved");
    assert.match(output, new RegExp("1 unsaved document\\(s\\): " + DOC));
    alice.provider.destroy();
  } finally {
    child.kill("SIGKILL");
  }
});

test("a stop that gives up leaves nothing running, so the process ends without being told to exit", async () => {
  // main.ts calls process.exit, which hides what a stop leaves behind. Code that embeds
  // the server, and a test run, would wait for ever.
  flask.putStatus = 503;
  const child = spawn(process.execPath, [new URL("./stop-unsaved.child.ts", import.meta.url).pathname, backendUrl, SECRET, DOC], {
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", (chunk) => (output += chunk));
  child.stderr.on("data", (chunk) => (output += chunk));
  const exited = new Promise<number | null>((resolve) => child.on("exit", (code) => resolve(code)));
  try {
    await until(() => output.includes("unsaved: " + DOC), "the stop to give up", 10_000);
    const code = await Promise.race([exited, sleep(5000).then(() => "still running")]);
    assert.equal(code, 0, "the process must end by itself once the stop has returned");
  } finally {
    child.kill("SIGKILL");
  }
});

// --- Permission checks that could not be made -------------------------------------------

test("a failed permission check is reported as retryable, not as a refusal", async () => {
  const { ws } = await start();
  flask.authorizeStatus = 500;
  const alice = await connect(ws, "alice-token");
  assert.deepEqual(alice.failures, ["backend-unavailable"]);
  assert.ok(flask.authorizeCalls >= 2, "the server retries before giving up");

  // Flask is back: the same connection may try again and gets in.
  flask.authorizeStatus = 200;
  await alice.provider.sendToken();
  alice.provider.startSync();
  await until(() => alice.provider.isSynced, "the retry to sync");
  alice.doc.getText("t").insert(0, "after the retry");
  await until(() => flask.stored.has(DOC), "the save");
  alice.provider.destroy();
});

test("one failed permission check is retried by the server without the client noticing", async () => {
  const { ws } = await start();
  flask.authorizeFailures = 1;
  const alice = await connect(ws, "alice-token");
  assert.deepEqual(alice.failures, []);
  assert.ok(alice.provider.isSynced);
  assert.equal(flask.authorizeCalls, 2);
  alice.provider.destroy();
});

test("an answer that says 'not now' is retryable; one that rejects the request is a refusal", async () => {
  const { ws } = await start();
  for (const status of [408, 429, 502, 503]) {
    flask.authorizeStatus = status;
    flask.authorizeCalls = 0;
    const alice = await connect(ws, "alice-token");
    assert.deepEqual(alice.failures, ["backend-unavailable"], String(status));
    assert.equal(flask.authorizeCalls, 3, `${status} is retried`);
    alice.provider.destroy();
  }
  for (const status of [400, 401, 403, 404, 413, 422]) {
    flask.authorizeStatus = status;
    flask.authorizeCalls = 0;
    const alice = await connect(ws, "alice-token");
    assert.deepEqual(alice.failures, ["permission-denied"], String(status));
    assert.equal(flask.authorizeCalls, 1, `${status} is not retried`);
    alice.provider.destroy();
  }
});

test("a real refusal is still a refusal", async () => {
  const { ws, http: base } = await start();
  const stranger = await connect(ws, "nobody");
  assert.deepEqual(stranger.failures, ["permission-denied"]);
  assert.equal(flask.authorizeCalls, 1, "a refusal is not retried");
  assert.equal(await gauge(base, "ymer_collab_auth_denied_total"), 1);
  stranger.provider.destroy();
});

test("a document that cannot be loaded is reported as retryable", async () => {
  const { server, ws } = await start();
  flask.getStatus = 500;
  const alice = await connect(ws, "alice-token");
  assert.deepEqual(alice.failures, ["backend-unavailable"]);
  assert.equal(server.hocuspocus.getDocumentsCount(), 0);
  alice.provider.destroy();
});

// --- Access taken away while connected --------------------------------------------------

test("a user whose access is removed is disconnected and cannot write any more", async () => {
  const { server, ws, http: base } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  const alice = await connect(ws, "alice-token");
  const bob = await connect(ws, "bob-token");
  alice.doc.getText("t").insert(0, "before");
  await until(() => bob.doc.getText("t").toString() === "before", "the first edit");

  flask.users.delete("alice-token");
  await until(() => alice.failures.includes("permission-denied"), "alice to be refused after the re-check");
  assert.equal(await gauge(base, "ymer_collab_auth_revoked_total"), 1);
  assert.equal(server.hocuspocus.getConnectionsCount(), 1, "only bob is still connected");

  alice.doc.getText("t").insert(0, "after removal ");
  await sleep(300);
  assert.equal(bob.doc.getText("t").toString(), "before");
  assert.ok(flask.puts.every((p) => !p.text.includes("after removal")));
  alice.provider.destroy();
  bob.provider.destroy();
});

test("a user downgraded to viewer reconnects read-only", async () => {
  const { ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  const alice = await connect(ws, "alice-token");
  const bob = await connect(ws, "bob-token");
  assert.deepEqual(alice.scopes, ["read-write"]);

  flask.users.set("alice-token", { id: "a1", display_name: "Alice", read_only: true, role: "viewer" });
  await until(() => alice.scopes.includes("readonly"), "alice to come back read-only");
  alice.doc.getText("t").insert(0, "sneaky");
  await sleep(200);
  assert.equal(bob.doc.getText("t").toString(), "");
  alice.provider.destroy();
  bob.provider.destroy();
});

test("re-checks keep a connection whose access is unchanged, also when Flask cannot answer", async () => {
  const { server, ws } = await start({ reauthInterval: 80, reauthTimeout: 300 });
  const alice = await connect(ws, "alice-token");
  const calls = flask.authorizeCalls;
  await until(() => flask.authorizeCalls >= calls + 2, "two re-checks");
  flask.down = true;
  const outage = flask.authorizeTimes.length;
  const began = Date.now();
  await sleep(400);
  // Flask comes back between two rounds: right after the service saw that it is down.
  const seen = flask.cutOff;
  await until(() => flask.cutOff > seen, "a round to end");
  flask.down = false;
  // One request per round while Flask is down: the next round is the retry. A round
  // starts at least 0.7 x 80 ms after the one before. (The Backend in these tests would
  // repeat a failed request after 10 and 20 ms, three requests a round.)
  const during = flask.authorizeTimes.length - outage;
  assert.ok(during >= 2, "the re-check goes on during the outage");
  assert.ok(during <= Math.ceil((Date.now() - began) / 56) + 1, `${during} requests in ${Date.now() - began} ms`);
  await sleep(200);
  assert.deepEqual(alice.failures, []);
  assert.deepEqual(alice.statuses.filter((s) => s === "disconnected"), []);
  assert.equal(server.hocuspocus.getConnectionsCount(), 1);
  alice.provider.destroy();
});

test("a removed user is kept only as long as Flask is down", async () => {
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  const alice = await connect(ws, "alice-token");
  flask.down = true;
  flask.users.delete("alice-token");
  await sleep(400);
  assert.equal(server.hocuspocus.getConnectionsCount(), 1, "nothing can be checked while Flask is down");
  flask.down = false;
  await until(() => alice.failures.includes("permission-denied"), "alice to be refused once Flask answers");
  assert.equal(server.hocuspocus.getConnectionsCount(), 0);
  alice.provider.destroy();
});

for (const status of [400, 413, 422]) {
  test(`a re-check that Flask answers with ${status} ends the connection`, async () => {
    // A removed user must not stay by making Flask reject the check itself (an
    // oversized token is answered 413): any answer that is not a yes is a no.
    const { server, ws, http: base } = await start({ reauthInterval: 100, reauthTimeout: 500 });
    const alice = await connect(ws, "alice-token");
    const bob = await connect(ws, "bob-token");
    flask.authorizeStatus = status;
    await until(() => alice.failures.includes("permission-denied"), "alice to be refused");
    await until(() => bob.failures.includes("permission-denied"), "bob to be refused");
    assert.equal(server.hocuspocus.getConnectionsCount(), 0);
    assert.equal(await gauge(base, "ymer_collab_auth_revoked_total"), 2);

    alice.doc.getText("t").insert(0, "after the refused check");
    await sleep(300);
    assert.equal(bob.doc.getText("t").toString(), "");
    assert.deepEqual(flask.puts, []);
    alice.provider.destroy();
    bob.provider.destroy();
  });
}

test("a re-check that Flask fails on while it answers otherwise is not a pass", async () => {
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  const alice = await connect(ws, "alice-token");
  const bob = await connect(ws, "bob-token");
  flask.authorizeStatus = 500;
  // The connections are closed; reconnecting is not possible either while the check
  // fails, and that is reported as an outage, not as lost access.
  await until(() => alice.failures.includes("backend-unavailable"), "alice to be asked to try again later");
  assert.ok(alice.statuses.includes("disconnected"), "the unchecked connection was closed");
  await until(() => server.hocuspocus.getConnectionsCount() === 0, "both connections to be closed");
  alice.doc.getText("t").insert(0, "typed while nothing could be checked");
  await sleep(300);
  assert.equal(bob.doc.getText("t").toString(), "");
  assert.deepEqual(alice.failures.filter((reason) => reason === "permission-denied"), []);
  alice.provider.destroy();
  bob.provider.destroy();
});

test("an oversized token is refused without asking Flask, on connect and on a re-check", async () => {
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  // JSON turns each control character into six, so a few megabytes of them would be
  // more than Flask accepts in one request.
  const huge = "\u0001".repeat(MAX_TOKEN_LENGTH + 1);
  const stranger = await connect(ws, huge);
  assert.deepEqual(stranger.failures, ["permission-denied"]);
  assert.equal(flask.authorizeCalls, 0);
  stranger.provider.destroy();

  let token = "alice-token";
  const alice = await connect(ws, async () => token);
  assert.deepEqual(alice.failures, []);
  flask.users.delete("alice-token");
  token = huge;
  await until(() => alice.failures.includes("permission-denied"), "alice to be refused");
  assert.equal(server.hocuspocus.getConnectionsCount(), 0);
  assert.ok(flask.longestToken <= MAX_TOKEN_LENGTH, `a token of ${flask.longestToken} characters reached Flask`);
  alice.provider.destroy();
});

test("an oversized document name is refused without asking Flask", async () => {
  const { ws } = await start();
  const stranger = await connect(ws, "alice-token", "\u0001".repeat(5000));
  assert.deepEqual(stranger.failures, ["permission-denied"]);
  assert.equal(flask.authorizeCalls, 0);
  stranger.provider.destroy();
});

test("connections that arrived together are not all re-checked at the same moment", async () => {
  const { ws } = await start({ reauthInterval: 800, reauthTimeout: 800 });
  const all = await Promise.all(Array.from({ length: 16 }, () => connect(ws, "alice-token")));
  const connected = flask.authorizeTimes.length;
  assert.equal(connected, 16);
  await until(() => flask.authorizeTimes.length >= 32, "every connection to be re-checked once");
  const round = flask.authorizeTimes.slice(connected, 32);
  const spread = Math.max(...round) - Math.min(...round);
  // Each is due somewhere in the last 240 ms of the interval. All sixteen landing
  // within 80 ms of each other by chance: about once in a million runs.
  assert.ok(spread >= 80, `all re-checks came within ${spread} ms`);
  assert.ok(Math.max(...round) - flask.authorizeTimes[0]! < 800 + 300, "nobody waits longer than the interval");
  for (const client of all) client.provider.destroy();
});

test("a token for another user does not pass a re-check", async () => {
  const { ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  let token = "alice-token";
  const client = await connect(ws, async () => token);
  // The browser signed in as someone else meanwhile: the connection must not keep
  // writing under the first user's name.
  token = "bob-token";
  await until(() => client.statuses.includes("disconnected"), "the connection to be reset");
  client.provider.destroy();
});

/** A client that connects normally and then never answers a request for a fresh token. */
function connectSilent(ws: string) {
  let asked = 0;
  return connect(ws, () => (asked++ === 0 ? Promise.resolve("alice-token") : new Promise<string>(() => {})));
}

test("a client that does not answer a re-check is disconnected", async () => {
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 150 });
  const silent = await connectSilent(ws);
  await until(() => silent.statuses.includes("disconnected"), "the silent client to be dropped");
  assert.equal(server.hocuspocus.getConnectionsCount(), 0);
  silent.provider.destroy();
});

test("an empty token in answer to a re-check counts as no answer, not as a refusal", async () => {
  // Apps up to 1.0.3 send an empty token when they could not fetch one, say during a
  // moment without network on a phone.
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  let failing = false;
  let empty = 0;
  const alice = await connect(ws, async () => {
    if (!failing) return "alice-token";
    empty += 1;
    return "";
  });
  failing = true;
  await until(() => empty > 0, "the re-check to be answered with an empty token");
  const checked = flask.authorizeCalls;
  await sleep(150);
  // Closed as refused, the app would connect again at once, still without a token, be
  // refused for real and show "You no longer have access to this page" until reopened.
  assert.equal(server.hocuspocus.getConnectionsCount(), 1, "the connection is kept until the answer is overdue");
  assert.equal(flask.authorizeCalls, checked, "Flask is not asked about an empty token");

  // The token can be fetched again by the time the unanswered check closes the
  // connection, so the app connects again and is let in.
  failing = false;
  await until(() => alice.scopes.length >= 2, "the app to be let in again", 5000);
  assert.deepEqual(alice.failures, []);
  alice.provider.destroy();
});

test("while Flask is down a client that cannot answer a re-check is kept", async () => {
  // With the API down a browser cannot fetch a fresh token, so silence says nothing.
  const { server, ws } = await start({ reauthInterval: 100, reauthTimeout: 150 });
  const silent = await connectSilent(ws);
  flask.getStatus = 503;
  await sleep(700);
  assert.deepEqual(silent.statuses.filter((s) => s === "disconnected"), []);
  assert.equal(server.hocuspocus.getConnectionsCount(), 1);

  // Flask is back: the next unanswered re-check closes the connection.
  flask.getStatus = 200;
  await until(() => silent.statuses.includes("disconnected"), "the silent client to be dropped");
  silent.provider.destroy();
});

test("the workspace events room is re-checked too", async () => {
  const { ws } = await start({ reauthInterval: 100, reauthTimeout: 500 });
  flask.users.set("alice-token", { id: "a1", display_name: "Alice", read_only: true, role: "viewer" });
  const member = await connect(ws, "alice-token", ROOM);
  assert.deepEqual(member.failures, []);
  flask.users.delete("alice-token");
  await until(() => member.failures.includes("permission-denied"), "the removed member to be refused");
  member.provider.destroy();
});

// --- Metrics ----------------------------------------------------------------------------

test("/metrics is not served to requests that came through a reverse proxy", async () => {
  const { http: base } = await start();
  assert.equal((await fetch(base + "/metrics")).status, 200);
  for (const header of ["X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded", "Via"]) {
    const response = await fetch(base + "/metrics", { headers: { [header]: "203.0.113.7" } });
    assert.equal(response.status, 404, header);
    assert.equal(await response.text(), "");
  }
});
