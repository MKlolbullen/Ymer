// Written by Ymer Factory: check package.json and the files the app loads.
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';

let pkg;
try {
  pkg = JSON.parse(readFileSync('package.json', 'utf8'));
} catch (err) {
  console.log(`package.json is missing or not valid JSON: ${err.message}`);
  process.exit(1);
}
const problems = [];
if (!pkg.name) problems.push('package.json has no name.');
if (!pkg.main || !existsSync(pkg.main)) problems.push(`package.json main (${pkg.main}) is missing.`);
if (!pkg.devDependencies?.electron) problems.push('package.json has no electron devDependency.');
if (!pkg.build?.appId) problems.push('package.json has no build.appId for electron-builder.');

// Every page in renderer/ must only load files that exist.
const walk = (dir) =>
  readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
const pages = existsSync('renderer') ? walk('renderer').filter((f) => f.endsWith('.html')) : [];
if (!pages.length) problems.push('There is no page in renderer/.');
const external = /^(?:[a-z]+:)?\/\/|^(?:data|mailto|tel|javascript):/i;
for (const page of pages) {
  const html = readFileSync(page, 'utf8');
  for (const [, ref] of html.matchAll(/(?:src|href)\s*=\s*["']([^"'#?]+)/g)) {
    if (!external.test(ref) && !existsSync(join(dirname(page), ref))) {
      problems.push(`${page} loads ${ref}, which does not exist.`);
    }
  }
}
if (problems.length) {
  console.log(problems.join('\n'));
  process.exit(1);
}
console.log(`${pkg.productName || pkg.name} ${pkg.version || ''}: main ${pkg.main}, ${pages.length} page(s).`);
