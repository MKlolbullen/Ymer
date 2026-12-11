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

/** The longest delay a Node timer holds (about 24.8 days). A longer one fires after 1 ms. */
export const MAX_TIMER_MS = 2_147_483_647;

/**
 * A wait in milliseconds. A typo such as "1m" must stop the start: as NaN it would make
 * a timer fire every millisecond. Empty means the default (Compose passes unset as "").
 *
 * `least` is the shortest wait that still works. Below it the start stops as well: with
 * a save retry of 0 a failing save is repeated without pause, and with a re-check
 * timeout of 0 no client can answer in time. `zeroIsOff` lets 0 through where it means "off".
 * A wait above MAX_TIMER_MS stops the start too: as a timer it would be no wait at all.
 */
function milliseconds(
  env: NodeJS.ProcessEnv,
  name: string,
  fallback: number,
  { least = 0, zeroIsOff = false } = {},
): number {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0) throw new Error(`${name} must be a number of milliseconds, not "${raw}".`);
  if (value < least && !(zeroIsOff && value === 0)) {
    const off = zeroIsOff ? " (or 0 to turn it off)" : "";
    throw new Error(`${name} must be at least ${least} milliseconds${off}, not "${raw}".`);
  }
  if (value > MAX_TIMER_MS) throw new Error(`${name} must be at most ${MAX_TIMER_MS} milliseconds, not "${raw}".`);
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
    saveRetry: milliseconds(env, "YMER_COLLAB_SAVE_RETRY_MS", 1000, { least: 100 }),
    saveRetryMax: milliseconds(env, "YMER_COLLAB_SAVE_RETRY_MAX_MS", 30000, { least: 100 }),
    reauthInterval: milliseconds(env, "YMER_COLLAB_REAUTH_MS", 60000, { least: 1000, zeroIsOff: true }),
    reauthTimeout: milliseconds(env, "YMER_COLLAB_REAUTH_TIMEOUT_MS", 20000, { least: 1000 }),
    // Docker stops a container 10 seconds after SIGTERM.
    shutdownGrace: milliseconds(env, "YMER_COLLAB_SHUTDOWN_GRACE_MS", 8000),
    quiet: env.YMER_ENV === "test",
    version: env.YMER_VERSION ?? "dev",
  };
}
