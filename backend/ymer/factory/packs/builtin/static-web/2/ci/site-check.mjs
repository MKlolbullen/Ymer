// Written by Ymer Factory: check that index.html and what it loads are there.
import { existsSync, readFileSync } from 'node:fs';

if (!existsSync('index.html')) {
  console.log('index.html is missing.');
  process.exit(1);
}
const html = readFileSync('index.html', 'utf8');
const refs = [...html.matchAll(/(?:src|href)\s*=\s*["']([^"'#?]+)/g)].map((m) => m[1]);
const external = /^(?:[a-z]+:)?\/\/|^(?:data|mailto|tel|javascript):/i;
const local = refs.filter((r) => !external.test(r));
const missing = local.filter((r) => !existsSync(r.replace(/^\.?\//, '')));
if (missing.length) {
  console.log('index.html refers to files that do not exist:\n' + missing.join('\n'));
  process.exit(1);
}
console.log(`index.html and the ${local.length} file(s) it loads are present.`);
