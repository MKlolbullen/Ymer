/**
 * Push edits made offline for pages that are not open right now.
 *
 * Each page listed as pending (offline/store.ts) gets a short-lived connection: its local
 * copy is loaded from IndexedDB, the provider syncs it with the server (Yjs sends only
 * what the server lacks), and once the server has confirmed everything the page is
 * taken off the list. Runs one page at a time: on start-up, whenever the browser comes
 * back online or the app comes back to the front, and once a minute while it is open.
 *
 * A page also leaves the list when the server refuses it (the user lost access). It
 * stays on it when access could not be checked (the API was down, or the token could
 * not be fetched) and when the collab service says it cannot save the page right now:
 * it has the edits then, but only in memory, so this device keeps offering them.
 */
import { HocuspocusProvider } from "@hocuspocus/provider";
import { useEffect } from "react";
import { IndexeddbPersistence } from "y-indexeddb";
import * as Y from "yjs";

import { collabUrl, DENIED, openPages, tokenSource } from "@/editor/collab";

import { clearPending, docName, pendingMark, pendingPages } from "./store";

const TIMEOUT_MS = 20_000;

/** The type of a message the collab service sent to everyone on the page, if it has one. */
function noticeType(payload: string): unknown {
  try {
    return (JSON.parse(payload) as { type?: unknown }).type;
  } catch {
    return undefined;
  }
}

export type SyncResult = "synced" | "read-only" | "denied" | "unavailable" | "timeout";

/** Sync one page's local copy with the server, then disconnect. */
export async function syncPage(userId: string, pageId: string): Promise<SyncResult> {
  const doc = new Y.Doc();
  const persistence = new IndexeddbPersistence(docName(userId, pageId), doc);
  await persistence.whenSynced;
  let provider: HocuspocusProvider | null = null;
  const token = tokenSource();
  try {
    return await new Promise<SyncResult>((resolve) => {
      const timer = setTimeout(() => resolve("timeout"), TIMEOUT_MS);
      const finish = (result: SyncResult) => {
        clearTimeout(timer);
        resolve(result);
      };
      // The service tells a newcomer when the page's last save failed ("save-failed").
      let unsaved = false;
      provider = new HocuspocusProvider({
        url: collabUrl(),
        name: pageId,
        document: doc,
        token: token.get,
        onAuthenticated: ({ scope }) => {
          if (scope === "readonly") finish("read-only");
        },
        onAuthenticationFailed: ({ reason }) => finish(!token.failed && reason === DENIED ? "denied" : "unavailable"),
        onStateless: ({ payload }) => {
          const type = noticeType(payload);
          if (type === "save-failed") unsaved = true;
          else if (type === "save-recovered") unsaved = false;
        },
        onUnsyncedChanges: ({ number }) => {
          // Give the server a moment to answer our reply to its own sync step. The sync
          // is finished either way, so the service has the edits and saves them when it
          // can; "synced" is only for edits it has no trouble storing.
          if (number === 0 && provider?.isSynced) setTimeout(() => finish(unsaved ? "unavailable" : "synced"), 300);
        },
      });
    });
  } finally {
    (provider as HocuspocusProvider | null)?.destroy();
    await persistence.destroy();
    doc.destroy();
  }
}

let running: Promise<void> | null = null;

/** Sync every pending page that is not open in this tab. Concurrent calls share one run. */
export function syncPendingPages(userId: string): Promise<void> {
  running ??= (async () => {
    for (const pageId of pendingPages(userId)) {
      if (openPages.has(pageId) || !navigator.onLine) continue;
      const mark = pendingMark(userId, pageId);
      const result = await syncPage(userId, pageId);
      // On "denied" the local copy stays (access may come back), but there is no point
      // retrying it on every start. A page marked again meanwhile (opened, edited and
      // closed before its own connection was let in) has edits the copy synced here
      // was loaded without, so it stays.
      if (result !== "timeout" && result !== "unavailable" && pendingMark(userId, pageId) === mark) clearPending(userId, pageId);
    }
  })().finally(() => {
    running = null;
  });
  return running;
}

/** How often the list is gone through again while the app stays open. */
const RETRY_MS = 60_000;

/** Keep pushing offline edits for the signed-in user. */
export function useBackgroundSync(userId: string | undefined): void {
  useEffect(() => {
    if (!userId) return;
    const run = () => void syncPendingPages(userId);
    run();
    window.addEventListener("online", run);
    // A page can land on the list, or stay on it, while the browser is online all along:
    // the collab service said it cannot save it, or access could not be checked. Without
    // another look it would stay listed until the next start, long after the server has
    // saved it, and signing out would warn about edits that are not at risk. A phone
    // stops timers while the app is in the background, hence the look on coming back.
    const timer = setInterval(run, RETRY_MS);
    const visible = () => {
      if (document.visibilityState === "visible") run();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      window.removeEventListener("online", run);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [userId]);
}
