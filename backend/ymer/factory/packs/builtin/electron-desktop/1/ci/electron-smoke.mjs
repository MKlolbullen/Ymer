// Written by Ymer Factory: start the app's main process and wait until its first window
// has loaded, then quit. Fails on errors in either process or when no window loads.
import { app } from 'electron';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const LIMIT = 45000;
const errors = [];
let done = false;
const finish = (code, message) => {
  if (done) return;
  done = true;
  if (message) console.log(message);
  if (errors.length) console.log(`Errors:\n${errors.join('\n')}`);
  app.exit(errors.length ? 1 : code);
};
const timer = setTimeout(() => finish(1, `No window finished loading within ${LIMIT / 1000} seconds.`), LIMIT);

process.on('uncaughtException', (err) => errors.push(`Main process: ${err.stack || err}`));
process.on('unhandledRejection', (err) => errors.push(`Main process: ${err?.stack || err}`));

app.on('browser-window-created', (_event, win) => {
  const page = win.webContents;
  page.on('console-message', (event) => {
    if (event.level === 'error') errors.push(`Page: ${event.message}`);
  });
  page.on('preload-error', (_e, path, err) => errors.push(`Preload ${path}: ${err.stack || err}`));
  page.on('render-process-gone', (_e, details) => finish(1, `The page crashed: ${details.reason}.`));
  page.on('did-fail-load', (_e, code, description, url) =>
    finish(1, `The window could not load ${url}: ${description} (${code}).`),
  );
  page.on('did-finish-load', () => {
    // Give the page's scripts a moment to run and report errors.
    setTimeout(() => {
      clearTimeout(timer);
      finish(0, `The window loaded ${page.getURL()} ("${win.getTitle()}").`);
    }, 1500);
  });
});

const pkg = JSON.parse(readFileSync('package.json', 'utf8'));
await import(pathToFileURL(resolve(pkg.main)).href);
