// Logic lives in src/ as plain ES modules with no Electron imports, so it is tested
// with node:test and shared by the main process and the page.
export function greeting(app) {
  return `Welcome to ${String(app || '').trim() || 'the app'}`;
}
