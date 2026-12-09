import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../src-tauri/relay/src/picker.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const tick = () => new Promise((resolve) => setImmediate(resolve));

async function picker({ deletion = "success", enumerate = true, enumerationError = false, cacheError = false, resetStatus = true } = {}) {
  const events = [];
  const nodes = new Map();
  for (const id of ["url", "error", "connect", "back", "version", "warn", "form"]) {
    nodes.set(id, { textContent: "", disabled: false, hidden: false, addEventListener(_, handler) { this.handler = handler; } });
  }
  const indexedDB = {
    deleteDatabase(name) {
      events.push(`delete:${name}`);
      const request = {};
      queueMicrotask(() => request[`on${deletion}`]?.());
      return request;
    },
  };
  if (enumerate) indexedDB.databases = async () => {
    if (enumerationError) throw new Error("enumeration failed");
    return [{ name: "ymer-doc:alice:private" }, { name: "unrelated" }];
  };
  const context = {
    document: { getElementById: (id) => nodes.get(id) },
    indexedDB,
    localStorage: { clear() { events.push("localStorage.clear"); } },
    sessionStorage: { clear() { events.push("sessionStorage.clear"); } },
    caches: {
      async keys() { if (cacheError) throw new Error("cache failed"); return []; },
      async delete() { return true; },
    },
    location: { replace(path) { events.push(`navigate:${path}`); } },
    async fetch(path) {
      events.push(`fetch:${path}`);
      if (path === "/__ymer/server") return { json: async () => ({ reset_pending: true }) };
      if (path === "/__ymer/reset-done") return { ok: resetStatus };
      throw new Error(`unexpected fetch: ${path}`);
    },
  };
  context.self = context;
  vm.runInNewContext(script, context);
  await tick();
  return { events, nodes, indexedDB };
}

for (const options of [
  { deletion: "error" },
  { deletion: "blocked" },
  { enumerate: false },
  { enumerationError: true },
  { cacheError: true },
]) {
  test(`server reset remains blocked after ${JSON.stringify(options)}`, async () => {
    const { events, nodes } = await picker(options);
    assert.ok(!events.includes("fetch:/__ymer/reset-done"));
    assert.ok(!events.includes("navigate:/"));
    assert.ok(!events.includes("localStorage.clear"), "retain the offline inventory for retry");
    assert.ok(nodes.get("error").textContent);
    assert.equal(nodes.get("connect").disabled, false);
    assert.equal(nodes.get("connect").textContent, "Retry cleanup");
  });
}

test("server reset acknowledges only successful cleanup", async () => {
  const { events } = await picker();
  assert.deepEqual(events, [
    "fetch:/__ymer/server", "delete:ymer-doc:alice:private", "localStorage.clear",
    "sessionStorage.clear", "fetch:/__ymer/reset-done", "navigate:/",
  ]);
});

test("a failed reset acknowledgement stays on the picker", async () => {
  const { events, nodes } = await picker({ resetStatus: false });
  assert.ok(events.includes("fetch:/__ymer/reset-done"));
  assert.ok(!events.includes("navigate:/"));
  assert.ok(nodes.get("error").textContent.includes("retry"));
});

test("retry performs cleanup without changing the chosen server again", async () => {
  const { events, nodes, indexedDB } = await picker({ deletion: "blocked" });
  indexedDB.deleteDatabase = (name) => {
    events.push(`retry-delete:${name}`);
    const request = {};
    queueMicrotask(() => request.onsuccess());
    return request;
  };
  await nodes.get("form").handler({ preventDefault() {} });
  assert.equal(events.filter((event) => event === "fetch:/__ymer/server").length, 1);
  assert.ok(events.includes("fetch:/__ymer/reset-done"));
  assert.equal(events.at(-1), "navigate:/");
});
