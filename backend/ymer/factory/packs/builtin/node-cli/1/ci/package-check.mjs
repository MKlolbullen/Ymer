// Written by Ymer Factory: check package.json and its bin entry.
import { existsSync, readFileSync } from 'node:fs';

let pkg;
try {
  pkg = JSON.parse(readFileSync('package.json', 'utf8'));
} catch (err) {
  console.log(`package.json is missing or not valid JSON: ${err.message}`);
  process.exit(1);
}
const bins = typeof pkg.bin === 'string' ? { [pkg.name]: pkg.bin } : (pkg.bin || {});
const problems = [];
if (!pkg.name) problems.push('package.json has no name.');
if (!Object.keys(bins).length) problems.push('package.json has no bin entry.');
for (const [name, path] of Object.entries(bins)) {
  if (!existsSync(path)) problems.push(`The command ${name} points at ${path}, which is missing.`);
}
if (problems.length) {
  console.log(problems.join('\n'));
  process.exit(1);
}
const names = Object.keys(bins).join(', ');
console.log(`Package ${pkg.name} ${pkg.version || ''} with command(s): ${names}`);
