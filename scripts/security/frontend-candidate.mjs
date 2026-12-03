// Temporary, read-only candidate investigation. No credentials or raw audits in logs.
import assert from "node:assert/strict";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const read = (p) => JSON.parse(readFileSync(p, "utf8"));
const groups = {
  lodash: { "lodash-es": "4.18.1" },
  nanoid3: { "@excalidraw/excalidraw": { nanoid: "3.3.20" } },
  nanoid4: { "@excalidraw/mermaid-to-excalidraw": { nanoid: "5.1.16" } },
  katex: { mermaid: { katex: "0.18.2" } },
  pwa: { "workbox-build": { glob: "14.0.6" }, "glob@14.0.6": { minimatch: "11.0.8" } },
};
function chosen(name) {
  assert(name === "combined" || Object.hasOwn(groups, name), "unknown candidate");
  return name === "combined" ? Object.assign({}, ...Object.values(groups)) : groups[name];
}
const [mode, arg, file, statusText] = process.argv.slice(2);
if (mode === "apply") {
  const pkg = read("package.json");
  assert(!pkg.overrides, "existing overrides require manual reconciliation");
  pkg.overrides = chosen(arg);
  writeFileSync("package.json", JSON.stringify(pkg, null, 2) + "\n");
} else if (mode === "validate") {
  const pkg = read("package.json"), lock = read("package-lock.json");
  assert.deepEqual(pkg.overrides, chosen(arg));
  assert.equal(lock.lockfileVersion, 3);
  assert.deepEqual(lock.packages[""].dependencies, pkg.dependencies);
  assert.deepEqual(lock.packages[""].devDependencies, pkg.devDependencies);
  for (const [path, entry] of Object.entries(lock.packages)) {
    if (!path) continue;
    if (entry.inBundle === true && !entry.resolved && !entry.integrity) {
      // Only pre-existing bundled entries covered by their registry parent's integrity.
      const bundled = {
        "@emnapi/core": "1.11.3",
        "@emnapi/runtime": "1.11.3",
        "@emnapi/wasi-threads": "1.2.3",
        "@napi-rs/wasm-runtime": "1.2.2",
        "@tybys/wasm-util": "0.10.3",
        tslib: "2.8.1",
      };
      const parent = "node_modules/@tailwindcss/oxide-wasm32-wasi";
      const prefix = parent + "/node_modules/";
      assert(path.startsWith(prefix), "unexpected bundled dependency path");
      assert.equal(bundled[path.slice(prefix.length)], entry.version);
      const carrier = lock.packages[parent];
      assert(carrier?.resolved && carrier?.integrity, "missing bundled carrier integrity");
      continue;
    }
    assert.equal(typeof entry.resolved, "string", "non-registry dependency");
    const url = new URL(entry.resolved);
    assert.equal(url.origin, "https://registry.npmjs.org");
    assert(!url.username && !url.password && !url.search && !url.hash);
    assert.match(entry.integrity, /^sha(512|1|256|384)-[A-Za-z0-9+/=]+$/);
  }
  for (const [path, entry] of Object.entries(lock.packages)) {
    if (/node_modules\/(?:lodash-es|nanoid|katex|glob|minimatch)$/.test(path))
      console.log(path, entry.version, entry.dev ? "dev" : "runtime");
  }
} else if (mode === "report") {
  const report = read(file);
  const entries = report.vulnerabilities;
  const count = report.metadata?.vulnerabilities?.total;
  assert(entries && Number.isInteger(count) && count === Object.keys(entries).length);
  assert.equal(Number(statusText), count ? 1 : 0, "audit infrastructure failure");
  console.log(arg + " affected entries: " + count);
  for (const [name, value] of Object.entries(entries).sort()) {
    assert.match(name, /^[@a-z0-9/._-]+$/i);
    assert(["info","low","moderate","high","critical"].includes(value.severity));
    console.log(arg, name, value.severity);
    for (const via of value.via ?? []) {
      if (typeof via !== "object") continue;
      const source = Number(via.source);
      if (Number.isSafeInteger(source)) console.log(arg, "advisory", source);
      if (typeof via.url === "string" && /^https:\/\/github\.com\/advisories\/GHSA-[a-z0-9-]+$/i.test(via.url))
        console.log(arg, "reference", via.url);
      if (typeof via.range === "string" && /^[0-9a-z.*<>=~^| \-]+$/i.test(via.range))
        console.log(arg, "affected range", via.range);
    }
  }
} else if (mode === "smoke") {
  // Resolve the actual transitive dependency from its consumer, not a random top-level copy.
  const rootRequire = createRequire(resolve("package.json"));
  const lock = read("package-lock.json");
  const pkgRoot = (path) => createRequire(resolve(path, "package.json"));
  const load = async (path, name) => import(pathToFileURL(pkgRoot(path).resolve(name)).href);
  for (const [path] of Object.entries(lock.packages)) {
    if (/node_modules\/@excalidraw\/(?:excalidraw|mermaid-to-excalidraw)$/.test(path)) {
      const n = await load(path, "nanoid");
      const generate = n.nanoid ?? n.default?.nanoid;
      assert.equal(typeof generate, "function");
      const ids = Array.from({length: 32}, () => generate(21));
      assert(ids.every(id => /^[A-Za-z0-9_-]{21}$/.test(id)));
      assert.equal(new Set(ids).size, ids.length);
    }
    if (/node_modules\/mermaid$/.test(path)) {
      const k = await load(path, "katex");
      const render = k.renderToString ?? k.default?.renderToString;
      assert.match(render("x^2 + y^2", {throwOnError: true, trust: false}), /katex/i);
    }
    if (/node_modules\/workbox-build$/.test(path)) {
      const g = await load(path, "glob");
      const glob = g.glob ?? g.default?.glob ?? g.default;
      assert.equal(typeof glob, "function");
      const files = await glob("src/**/*.{ts,tsx}", {cwd: process.cwd(), nodir: true});
      assert(files.length > 0);
    }
  }
  // Existing build must contain a usable entry and service-worker output.
  assert(existsSync("dist/index.html"));
  assert(existsSync("dist/sw.js") || existsSync("dist/service-worker.js"),
    "expected PWA service worker missing");
  console.log("Functional dependency smoke checks passed");
} else {
  throw new Error("unknown mode");
}
