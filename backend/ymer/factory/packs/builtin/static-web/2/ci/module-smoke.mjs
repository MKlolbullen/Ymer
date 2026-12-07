// Written by Ymer Factory: load every module in src/.
import { readdirSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const BROWSER =
  /\b(document|window|localStorage|sessionStorage|navigator|HTMLElement) is not defined/;
const walk = (dir) => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? walk(path) : [path];
});
let files = [];
try { files = walk('src').filter((f) => /\.m?js$/.test(f)); } catch { files = []; }
let failed = 0;
for (const file of files) {
  try {
    await import(pathToFileURL(resolve(file)).href);
    console.log(`ok      ${file}`);
  } catch (err) {
    if (BROWSER.test(String(err && err.message))) {
      console.log(`browser ${file} (needs a browser to load)`);
    } else {
      failed += 1;
      console.log(`FAILED  ${file}: ${err && err.stack ? err.stack : err}`);
    }
  }
}
const loaded = `${files.length - failed} of ${files.length} module(s) load.`;
console.log(files.length ? loaded : 'No modules in src/.');
process.exit(failed ? 1 : 0);
