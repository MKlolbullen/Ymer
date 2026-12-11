/** Settings from environment variables (and the repo-root .env in development). */

export type Config = {
  port: number;
  /** Base URL of the Flask app, without a trailing slash. */
  backendUrl: string;
  /** Must match YMER_COLLAB_SECRET on the Flask side. */
  collabSecret: string;
  /** Milliseconds to wait after the last change before saving. */
  debounce: number;
  /** Longest a document may stay unsaved while edits keep coming. */
  maxDebounce: number;
  /** Wait before saving again after a failed save; doubles each time, up to saveRetryMax. */
  saveRetry: number;
  saveRetryMax: number;
  /** How often an open connection must prove it still has access. 0 turns the check off. */
  reauthInterval: number;
  /** How long a client has to answer that check before it is disconnected. */
  reauthTimeout: number;
  /** Longest a shutdown waits for unsaved documents. Keep it under the container's stop timeout. */
  shutdownGrace: number;
  quiet: boolean;
  /** Reported by /metrics; the release images set YMER_VERSION. */
  version: string;
};

/**
 * A wait in milliseconds. A typo such as "1m" must stop the start: as NaN it would make
 * a timer fire every millisecond. Empty means the default (Compose passes unset as "").
 */
function milliseconds(env: NodeJS.ProcessEnv, name: string, fallback: number): number {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0) throw new Error(`${name} must be a number of milliseconds, not "${raw}".`);
  return value;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const production = env.YMER_ENV === "production";
  const collabSecret = env.YMER_COLLAB_SECRET ?? "change-me-collab";
  if (production && (collabSecret === "change-me-collab" || collabSecret.length < 32)) {
    throw new Error("Set YMER_COLLAB_SECRET to a random value of at least 32 characters.");
  }
  return {
    port: Number(env.YMER_COLLAB_PORT ?? 1234),
    backendUrl: (env.YMER_COLLAB_BACKEND_URL ?? "http://localhost:5000").replace(/\/+$/, ""),
    collabSecret,
    debounce: Number(env.YMER_COLLAB_DEBOUNCE_MS ?? 2000),
    maxDebounce: Number(env.YMER_COLLAB_MAX_DEBOUNCE_MS ?? 10000),
    saveRetry: milliseconds(env, "YMER_COLLAB_SAVE_RETRY_MS", 1000),
    saveRetryMax: milliseconds(env, "YMER_COLLAB_SAVE_RETRY_MAX_MS", 30000),
    reauthInterval: milliseconds(env, "YMER_COLLAB_REAUTH_MS", 60000),
    reauthTimeout: milliseconds(env, "YMER_COLLAB_REAUTH_TIMEOUT_MS", 20000),
    // Docker stops a container 10 seconds after SIGTERM.
    shutdownGrace: milliseconds(env, "YMER_COLLAB_SHUTDOWN_GRACE_MS", 8000),
    quiet: env.YMER_ENV === "test",
    version: env.YMER_VERSION ?? "dev",
  };
}
