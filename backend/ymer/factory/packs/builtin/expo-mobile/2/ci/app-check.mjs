// Written by Ymer Factory: check package.json and app.json for an Expo app.
import { existsSync, readFileSync } from 'node:fs';

const read = (path) => {
  try {
    return JSON.parse(readFileSync(path, 'utf8'));
  } catch (err) {
    console.log(`${path} is missing or not valid JSON: ${err.message}`);
    process.exit(1);
  }
};
const pkg = read('package.json');
const config = read('app.json').expo || {};
const problems = [];
if (!pkg.dependencies?.expo) problems.push('package.json does not depend on expo.');
if (!pkg.main || !existsSync(pkg.main)) problems.push(`package.json main (${pkg.main}) is missing.`);
if (!config.name) problems.push('app.json has no expo.name.');
if (!config.slug) problems.push('app.json has no expo.slug.');
const id = /^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$/;
if (!id.test(config.android?.package || '')) problems.push('app.json needs expo.android.package (like com.example.app).');
if (!id.test(config.ios?.bundleIdentifier || '')) problems.push('app.json needs expo.ios.bundleIdentifier.');
if (problems.length) {
  console.log(problems.join('\n'));
  process.exit(1);
}
console.log(`${config.name} ${config.version || ''}: ${config.android.package} (Android), ${config.ios.bundleIdentifier} (iOS).`);
