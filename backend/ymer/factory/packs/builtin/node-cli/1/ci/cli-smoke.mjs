// Written by Ymer Factory: start the command with --help.
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

const pkg = JSON.parse(readFileSync('package.json', 'utf8'));
const bin = typeof pkg.bin === 'string' ? pkg.bin : Object.values(pkg.bin || {})[0];
const done = spawnSync(process.execPath, [bin, '--help'], { encoding: 'utf8', timeout: 20000 });
const out = `${done.stdout || ''}${done.stderr || ''}`;
console.log(`$ node ${bin} --help\n${out.trim()}`);
if (done.error) {
  console.log(`The command did not finish: ${done.error.message}`);
  process.exit(1);
}
if (done.status === 0) process.exit(0);
// Commands without a --help option refuse it; that still shows they start.
if (out.includes('ERR_PARSE_ARGS')) {
  console.log('The command started (it has no --help option).');
  process.exit(0);
}
console.log(`The command exited with code ${done.status}.`);
process.exit(1);
