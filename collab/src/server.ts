import { timingSafeEqual } from "node:crypto";

import { Database } from "@hocuspocus/extension-database";
import { Logger } from "@hocuspocus/extension-logger";
import { Server, type Connection, type Hocuspocus } from "@hocuspocus/server";

import { AccessDenied, Backend, DocumentGone, StoreRejected } from "./backend.ts";
import { MAX_TIMER_MS, type Config } from "./config.ts";
import { newCounters, renderMetrics } from "./metrics.ts";

/** What each connection carries after authentication. */
export type Context = {
  user: { id: string; name: string };
  role: string;
};

/**
 * Messages clients may relay to everyone else on the same document, e.g. "comments
 * changed, refetch". Anything else is dropped so the channel cannot be used to push
 * arbitrary data to other users.
 */
export const RELAYED_MESSAGES = new Set(["comments-changed", "versions-changed", "files-changed"]);

export function relayable(payload: string): boolean {
  if (payload.length > 512) return false;
  try {
    const message = JSON.parse(payload) as { type?: unknown };
    return typeof message.type === "string" && RELAYED_MESSAGES.has(message.type);
  } catch {
    return false;
  }
}

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const EVENTS_ROOM = new RegExp("^workspace-events:" + UUID + "$");
const EVENTS_PATH = new RegExp("^/internal/database-changed/(" + UUID + ")$");
export const DATABASE_CHANGED = JSON.stringify({ type: "database-changed" });

/**
 * Sent to everyone on a document when its save starts failing and when that is over (it
 * was saved, or its page was deleted), so the app can say so and keep its own copy
 * marked as not yet on the server meanwhile.
 */
export const SAVE_FAILED = JSON.stringify({ type: "save-failed" });
export const SAVE_RECOVERED = JSON.stringify({ type: "save-recovered" });

/**
 * The reason a client gets when Flask could not be asked (down, restarting, an error).
 * Hocuspocus sends a failed hook's `reason` to the client and uses "permission-denied"
 * when there is none, so without this an outage would look like lost access.
 */
export const BACKEND_UNAVAILABLE = "backend-unavailable";

/** What went wrong, in one line: the message, and the reason behind a failed request. */
function brief(error: unknown): string {
  if (!(error instanceof Error)) return String(error);
  const cause = error.cause as { code?: unknown; message?: unknown } | undefined;
  const why = cause?.code ?? cause?.message;
  return why === undefined ? error.message : `${error.message}: ${String(why)}`;
}

function unavailable(cause: unknown): Error {
  return Object.assign(new Error("The backend could not be reached", { cause }), { reason: BACKEND_UNAVAILABLE });
}

// WebSocket close codes, as @hocuspocus/common names them.
const RESET = { code: 4205, reason: "Reset Connection" };
const UNAUTHORIZED = { code: 4401, reason: "Unauthorized" };
const FORBIDDEN = { code: 4403, reason: "Forbidden" };

/** Headers a reverse proxy adds. Prometheus, scraping over the private network, sends none. */
const PROXY_HEADERS = ["x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "forwarded", "via"];

function validSecret(value: unknown, expected: string): boolean {
  if (typeof value !== "string") return false;
  const a = Buffer.from(value), b = Buffer.from(expected);
  return a.length === b.length && timingSafeEqual(a, b);
}

/**
 * A save Flask refuses is tried again after this many times the longest pause between
 * the retries of an outage (5 minutes with the defaults). The same bytes get the same
 * answer, so there is no hurry, but the cause may be put right without the document
 * changing: a collab secret that did not match, a size limit that was raised.
 */
const REFUSED_RETRY_FACTOR = 10;

/** A document whose last save failed. */
type Unsaved = {
  failures: number;
  timer: NodeJS.Timeout | null;
  again: () => unknown;
  /** Flask refused the document itself, so it is tried again only now and then. */
  refused: boolean;
  /** Flask refused it in an attempt made while stopping: a stop has nothing to wait for. */
  final: boolean;
};

/**
 * When a connection must next prove its access, since when it owes us a fresh token,
 * and whether Flask is being asked about the one it sent.
 */
type AccessCheck = { due: number; asked: number | null; verifying: boolean };

export type CollabServer = Server<Context> & {
  /**
   * Stop the server. Unsaved documents are tried again until `graceMs` is over, or until
   * the only ones left are documents Flask refuses; then it gives up and returns their
   * names (empty when everything was saved).
   */
  shutdown(graceMs?: number): Promise<string[]>;
};

export function createServer(config: Config, backend = new Backend(config.backendUrl, config.collabSecret)): CollabServer {
  const counters = newCounters();

  // --- Saves that failed ---------------------------------------------------------------
  // Hocuspocus acknowledges an edit to the client before it is saved, runs the save once,
  // and unloads a document when its last client leaves. So a failed save has to be
  // repeated here, and the document kept in memory until one succeeds; otherwise the
  // edit exists nowhere but in that client's browser.
  const unsaved = new Map<string, Unsaved>();
  /** A stop has begun. */
  let stopping = false;
  /** Its wait is over: nothing is tried any more. */
  let stopped = false;
  /** While stopping: ends the wait when only documents Flask refuses are left. */
  let onlyRefusedLeft: (() => void) | null = null;

  /** `closing`: the attempt began after the stop did, so it carried every last edit. */
  function saveFailed(instance: Hocuspocus, documentName: string, error: unknown, again: () => unknown, closing: boolean): void {
    let entry = unsaved.get(documentName);
    if (!entry) {
      entry = { failures: 0, timer: null, again, refused: false, final: false };
      unsaved.set(documentName, entry);
      instance.documents.get(documentName)?.broadcastStateless(SAVE_FAILED);
    }
    if (entry.timer) clearTimeout(entry.timer);
    entry.failures += 1;
    entry.again = again;
    entry.timer = null;
    entry.final = false;
    let delay: number;
    if (error instanceof StoreRejected) {
      // Flask said no to the document as it is, and would say so again right away. It
      // stays in memory and counts as unsaved. It is tried again when it changes (the
      // save Hocuspocus runs then), at a stop, and at long intervals in between.
      delay = Math.min(REFUSED_RETRY_FACTOR * config.saveRetryMax, MAX_TIMER_MS);
      if (!entry.refused) {
        console.error(
          `ymer-collab: Flask refuses to store document ${documentName} (HTTP ${error.status}). It is kept in memory ` +
            `and tried again every ${Math.round(delay / 1000)} seconds, when it changes and when the service stops.`,
        );
      }
      entry.refused = true;
      if (stopping) {
        // The stop tries every document once more. An attempt that began before the
        // stop is not that one: an edit may have come in behind it.
        if (!closing && !stopped) return void again();
        entry.final = true;
        stopWaitingForRefused(instance);
        return;
      }
    } else {
      entry.refused = false;
      if (stopped) return;
      // Up to a fifth sooner, each time anew: documents that failed in the same moment
      // would otherwise all be sent to Flask in the same moment again, for as long as
      // the outage lasts and when it ends.
      delay = Math.min(config.saveRetry * 2 ** (entry.failures - 1), config.saveRetryMax) * (0.8 + 0.2 * Math.random());
    }
    entry.timer = setTimeout(() => {
      entry.timer = null;
      void again();
    }, delay);
  }

  /**
   * While stopping: if every document still loaded is one Flask refused in this stop,
   * end the wait. Trying the same bytes again for the rest of the grace period would
   * get the same answer.
   */
  function stopWaitingForRefused(instance: Hocuspocus): void {
    if (!onlyRefusedLeft) return;
    let refused = 0;
    for (const name of instance.documents.keys()) {
      if (EVENTS_ROOM.test(name)) continue;
      if (!unsaved.get(name)?.final) return;
      refused += 1;
    }
    if (refused > 0) onlyRefusedLeft();
  }

  /**
   * The document is saved, or can never be: stop retrying and let it unload. Whoever is
   * still on it is told in both cases. When the page is gone there is nothing left to
   * save, so their app must stop saying the server cannot save and stop keeping the
   * page on its list of edits to push.
   */
  function saveSettled(instance: Hocuspocus, documentName: string): void {
    const entry = unsaved.get(documentName);
    if (!entry) return;
    if (entry.timer) clearTimeout(entry.timer);
    unsaved.delete(documentName);
    instance.documents.get(documentName)?.broadcastStateless(SAVE_RECOVERED);
  }

  // --- Access that changes while a document is open -------------------------------------
  // Flask is asked who may connect only when a connection opens, and the token it checks
  // lives two minutes. So every open connection is asked for a fresh token now and then
  // (the provider answers on its own) and Flask checks that one. A connection that lost
  // access, lost write access, or whose access could not be checked is closed; the client
  // then reconnects and is refused or gets its new role. The one exception: while Flask
  // itself is down nothing can be checked (a client cannot even get a token), so then
  // connections are kept and asked again later.
  const checks = new WeakMap<Connection, AccessCheck>();
  let sweeper: NodeJS.Timeout | null = null;
  let probe: Promise<boolean> | null = null;

  /**
   * The next check of a connection: within one interval, each at its own moment. After a
   * restart every client reconnects within seconds; without the spread all of them would
   * ask the API for a token, and this service would ask Flask, in the same second of
   * every minute from then on.
   */
  function nextCheck(): AccessCheck {
    return { due: Date.now() + config.reauthInterval * (0.7 + 0.3 * Math.random()), asked: null, verifying: false };
  }

  /** Whether Flask answers right now. Callers at the same moment share one request. */
  function flaskAnswers(): Promise<boolean> {
    probe ??= backend.answers().finally(() => {
      probe = null;
    });
    return probe;
  }

  function drop(connection: Connection, event: { code: number; reason: string }): void {
    checks.delete(connection);
    // First off the document, so nothing more this client sends is applied.
    connection.close(event);
    connection.webSocket.close(event.code, event.reason);
  }

  function sweep(instance: Hocuspocus): void {
    const now = Date.now();
    const silent: Connection[] = [];
    for (const document of instance.documents.values()) {
      for (const connection of document.getConnections()) {
        const check = checks.get(connection);
        if (!check || check.verifying) continue;
        if (check.asked !== null) {
          if (now - check.asked >= config.reauthTimeout) silent.push(connection);
        } else if (now >= check.due) {
          check.asked = now;
          connection.requestToken();
        }
      }
    }
    if (silent.length > 0) void settleUnchecked(silent);
  }

  /**
   * Connections whose access could not be checked: the client did not answer in time, or
   * Flask did not give a yes or a no for its token. That is not a pass. If Flask answers
   * at all, the connection is closed and has to prove itself by connecting again; only
   * when Flask itself is down is it kept and asked again.
   */
  async function settleUnchecked(connections: Connection[]): Promise<void> {
    for (const connection of connections) {
      const check = checks.get(connection);
      if (check) check.verifying = true;
    }
    const answers = await flaskAnswers();
    for (const connection of connections) {
      if (!checks.has(connection)) continue;
      if (answers) drop(connection, UNAUTHORIZED);
      else checks.set(connection, nextCheck());
    }
  }

  function stopSweeping(): void {
    if (sweeper) clearInterval(sweeper);
    sweeper = null;
  }

  const server = new Server<Context>({
    port: config.port,
    name: "ymer-collab",
    quiet: config.quiet,
    debounce: config.debounce,
    maxDebounce: config.maxDebounce,
    // main.ts handles the signals: Hocuspocus's own handler waits for every document to
    // be saved, with no limit, and so never exits while Flask is down.
    stopOnSignals: false,
    websocketOptions: { maxPayload: 10 * 1024 * 1024 },

    extensions: [
      ...(config.quiet ? [] : [new Logger({ onChange: false, onLoadDocument: false })]),
      new Database({
        fetch: async ({ documentName }) => {
          if (EVENTS_ROOM.test(documentName)) return null;
          try {
            return await backend.fetchDocument(documentName);
          } catch (error) {
            counters.loadErrors += 1;
            throw unavailable(error);
          }
        },
        store: async ({ state, ...payload }) => {
          const { documentName, document, instance, lastContext } = payload;
          if (EVENTS_ROOM.test(documentName)) return;
          counters.stores += 1;
          const closing = stopping;
          try {
            await backend.storeDocument(documentName, state, lastContext?.user?.id);
          } catch (error) {
            counters.storeErrors += 1;
            if (error instanceof DocumentGone) {
              saveSettled(instance, documentName);
              // Hocuspocus keeps a document whose save failed. This one can never be
              // saved, so let it go once this save has returned, if nobody has it open.
              setTimeout(() => void instance.unloadDocument(document), 0);
            } else {
              // The retry runs the whole store hook again, so it sends the document as it
              // is then, including edits made in the meantime.
              const again = () => {
                if (instance.documents.get(documentName) === document) return instance.storeDocumentHooks(document, payload, true);
              };
              saveFailed(instance, documentName, error, again, closing);
              // Hocuspocus logs what a failed save throws, twice if it is an Error, with
              // the stack each time. An outage repeats that for every unsaved document
              // at every retry, so it gets one line.
              const why = brief(error);
              const what = why.includes(documentName) ? why : `store ${documentName} failed: ${why}`;
              throw `${what} (failed attempts in a row: ${unsaved.get(documentName)?.failures ?? 1})`;
            }
            throw error;
          }
          saveSettled(instance, documentName);
        },
      }),
    ],

    async onListen({ instance }) {
      if (config.reauthInterval <= 0) return;
      // Often enough that connections due at different moments are asked at different moments.
      const every = Math.min(1000, Math.max(25, Math.min(config.reauthInterval, config.reauthTimeout) / 20));
      sweeper = setInterval(() => sweep(instance), every);
      sweeper.unref();
    },

    async onDestroy() {
      stopSweeping();
    },

    async onAuthenticate({ token, documentName, connectionConfig }) {
      try {
        const auth = await backend.authorize(token, documentName);
        // Viewers and commenters get the live document but their edits are discarded.
        connectionConfig.readOnly = EVENTS_ROOM.test(documentName) || auth.read_only;
        return { user: { id: auth.user.id, name: auth.user.display_name }, role: auth.role };
      } catch (error) {
        if (error instanceof AccessDenied) {
          counters.authDenied += 1;
          throw new Error("Permission denied");
        }
        counters.authErrors += 1;
        throw unavailable(error);
      }
    },

    async connected({ connection, documentName }) {
      checks.set(connection, nextCheck());
      if (unsaved.has(documentName)) connection.sendStateless(SAVE_FAILED);
    },

    /** A client sent a token on an open connection: the answer to `requestToken()` above. */
    async onTokenSync({ token, documentName, connection, context }) {
      // Only a token we asked for is checked, and one at a time, so a client cannot make
      // this service flood Flask with permission checks.
      const check = checks.get(connection);
      if (!check || check.asked === null || check.verifying) return;
      // Apps up to 1.0.3 answer with an empty token when they could not fetch one. That
      // is no answer, not a refusal: closed as refused, they connect again at once,
      // still without a token, and then show "You no longer have access" until the page
      // is reopened. Like any client that does not answer, they have until the timeout.
      if (token === "") return;
      let auth;
      check.verifying = true;
      try {
        // Asked once: the next round is the retry, and a slow Flask is not asked more.
        auth = await backend.authorize(token, documentName, { retry: false });
      } catch (error) {
        if (error instanceof AccessDenied) {
          counters.authRevoked += 1;
          drop(connection, FORBIDDEN);
          return;
        }
        counters.authErrors += 1;
        await settleUnchecked([connection]);
        return;
      }
      const readOnly = EVENTS_ROOM.test(documentName) || auth.read_only;
      if (auth.user.id !== context.user.id || (readOnly && !connection.readOnly)) {
        // Someone else is signed in on that browser now, or this user may no longer
        // write. Stop accepting edits at once; the client reconnects into its new role.
        counters.authRevoked += 1;
        connection.readOnly = true;
        drop(connection, RESET);
        return;
      }
      if (checks.has(connection)) checks.set(connection, nextCheck());
    },

    async beforeUnloadDocument({ documentName }) {
      // Rejecting keeps the document loaded; with no message Hocuspocus does not log it.
      if (unsaved.has(documentName)) throw null;
    },

    async afterUnloadDocument({ documentName, instance }) {
      const entry = unsaved.get(documentName);
      if (entry?.timer) clearTimeout(entry.timer);
      unsaved.delete(documentName);
      stopWaitingForRefused(instance);
    },

    async onStateless({ payload, document, connection, documentName }) {
      // Workspace rooms only receive server-originated events; never relay client payloads.
      if (EVENTS_ROOM.test(documentName) || !relayable(payload)) return;
      document.broadcastStateless(payload, (other) => other !== connection);
    },

    async onRequest({ request, response, instance }) {
      const match = EVENTS_PATH.exec(request.url ?? "");
      if (match) {
        if (request.method !== "POST") response.writeHead(405).end();
        else if (!validSecret(request.headers["x-ymer-collab-secret"], config.collabSecret)) response.writeHead(401).end();
        else {
          instance.documents.get("workspace-events:" + match[1])?.broadcastStateless(DATABASE_CHANGED);
          response.writeHead(204).end();
        }
        throw null;
      }
      if (request.url === "/metrics") {
        // Prometheus scrapes this port directly. A request a reverse proxy passed on
        // comes from outside and gets nothing. (The bundled nginx also blocks the path.)
        if (PROXY_HEADERS.some((header) => request.headers[header] !== undefined)) {
          response.writeHead(404).end();
          throw null;
        }
        const gauges = {
          connections: instance.getConnectionsCount(),
          documents: instance.getDocumentsCount(),
          unsaved: unsaved.size,
        };
        response.writeHead(200, { "Content-Type": "text/plain; version=0.0.4" });
        response.end(renderMetrics(counters, gauges, config.version));
        throw null;
      }
      if (request.url === "/health") {
        response.writeHead(200, { "Content-Type": "application/json" });
        response.end(JSON.stringify({ status: "ok", service: "ymer-collab" }));
        // Hocuspocus treats a rejected onRequest as "handled, stop here".
        throw null;
      }
    },
  });

  async function shutdown(graceMs = config.shutdownGrace): Promise<string[]> {
    stopSweeping();
    stopping = true;
    let timer: NodeJS.Timeout | undefined;
    const grace = new Promise<boolean>((resolve) => {
      timer = setTimeout(() => resolve(false), graceMs);
    });
    const refused = new Promise<boolean>((resolve) => {
      onlyRefusedLeft = () => resolve(false);
    });
    // destroy() closes the connections, saves what is waiting to be saved and resolves
    // once every document is unloaded, which an unsaved one never is.
    const destroyed = server.destroy().then(() => true);
    // Do not sit out a long pause: try the unsaved ones now, then at short intervals.
    for (const entry of unsaved.values()) {
      if (entry.timer) clearTimeout(entry.timer);
      entry.timer = null;
      entry.failures = 0;
      entry.final = false;
      void entry.again();
    }
    const finished = await Promise.race([destroyed, grace, refused]);
    clearTimeout(timer);
    onlyRefusedLeft = null;
    if (finished) return [];
    stopped = true;
    for (const entry of unsaved.values()) if (entry.timer) clearTimeout(entry.timer);
    // A loaded document keeps a timer of its own (for who is present). Nothing unloads
    // these any more, and the process must be able to end without being told to exit.
    for (const document of server.hocuspocus.documents.values()) document.destroy();
    return [...server.hocuspocus.documents.keys()].filter((name) => !EVENTS_ROOM.test(name));
  }

  return Object.assign(server, { shutdown });
}
