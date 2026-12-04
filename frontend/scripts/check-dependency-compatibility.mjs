import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// Exercise the actual consumer resolution paths, not a hoisted minimatch copy.
const require = createRequire(new URL("../package.json", import.meta.url));
const jake = require("jake");
const fromJake = createRequire(require.resolve("jake"));
const fromFilelist = createRequire(fromJake.resolve("filelist"));
const legacy = fromFilelist("minimatch");
assert.equal(typeof legacy, "function", "filelist needs callable minimatch");
assert(legacy("a.txt", "*.txt"));
const fromWorkbox = createRequire(require.resolve("workbox-build"));
const fromGlob = createRequire(fromWorkbox.resolve("glob"));
const modern = fromGlob("minimatch");
assert.equal(typeof modern.minimatch, "function");
assert(modern.minimatch("a.txt", "*.txt"));
const original = process.cwd();
const dir = mkdtempSync(join(tmpdir(), "ymer-filelist-"));
try {
  process.chdir(dir);
  for (const name of ["keep.txt", "skip.txt", "other.js"]) writeFileSync(name, "");
  const files = new jake.FileList();
  files.include("*.txt");
  files.exclude("skip.txt");
  assert.deepEqual(files.toArray().sort(), ["keep.txt"]);
} finally {
  process.chdir(original);
  rmSync(dir, { recursive: true, force: true });
}
console.log("Jake/Filelist and Workbox minimatch compatibility passed");
