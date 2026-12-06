/** Logic lives in src/lib as plain TypeScript, so it is tested without a phone. */
export function greeting(app: string): string {
  return `Welcome to ${app.trim() || 'the app'}`;
}
