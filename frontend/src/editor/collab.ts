import { HocuspocusProvider } from "@hocuspocus/provider";
import { useEffect, useRef, useState } from "react";
import { IndexeddbPersistence } from "y-indexeddb";
import * as Y from "yjs";

import { collabToken } from "@/lib/api";
import { getSession } from "@/lib/session";
import { clearPending, docName, isKnown, markKnown, markPending } from "@/offline/store";

/** The collab service is proxied at /collab in development (vite.config.ts). */
export function collabUrl(): string {
  const configured = import.meta.env.VITE_COLLAB_URL as string | undefined;
  if (configured) return configured;
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${window.location.host}/collab`;
}

export type CollabStatus = "connecting" | "connected" | "disconnected" | "denied";
export type CollabSession = { doc: Y.Doc; provider: HocuspocusProvider };
export type Notice = "comments-changed" | "versions-changed";

/**
 * The one reason that means "you may not open this page". The collab service sends it
 * when the API refused. Any other reason (the API could not be asked, the token could
 * not be fetched) says nothing about access and is worth another try.
 */
export const DENIED = "permission-denied";

/**
 * A token source for one provider that remembers whether its last fetch failed. The
 * provider reports a failed fetch as a failed authentication; this tells the two apart.
 */
export function tokenSource() {
  const source = {
    failed: false,
    get: async (): Promise<string> => {
      try {
        const token = await collabToken();
        source.failed = false;
        return token;
      } catch (error) {
        source.failed = true;
        throw error;
      }
    },
  };
  return source;
}

const RETRY_MS = 1000;
const RETRY_MAX_MS = 15_000;

/** The wait before sending a token again on an open socket: 1 s, 2 s, 4 s ... at most 15 s. */
export function retryDelay(attempts: number): number {
  return Math.min(RETRY_MS * 2 ** attempts, RETRY_MAX_MS);
}

/** Pages open in this tab; the background sync leaves these to their own session. */
export const openPages = new Set<string>();

/**
 * One Yjs document and Hocuspocus connection per open page. A short-lived collab token
 * is fetched on every (re)connect (the login cookies are not readable from here).
 *
 * The document is also kept in IndexedDB (see offline/store.ts), so a page opened
 * before can be read and edited without a connection. `synced` is true once there is
 * real content to show: the server answered, or the local copy of a page that was
 * synced before has loaded.
 *
 * `status` is "connected" only once the server has let this user in, not when the socket
 * opens. `unsaved` is true while the server holds edits it cannot store.
 */
export function useCollabSession(pageId: string, onNotice: (notice: Notice) => void) {
  const [session, setSession] = useState<CollabSession | null>(null);
  const [status, setStatus] = useState<CollabStatus>("connecting");
  const [synced, setSynced] = useState(false);
  const [readOnly, setReadOnly] = useState(false);
  const [unsaved, setUnsaved] = useState(false);
  /** Whether this device has a usable copy of the page (null until IndexedDB answers). */
  const [localCopy, setLocalCopy] = useState<boolean | null>(null);
  const noticeRef = useRef(onNotice);
  noticeRef.current = onNotice;

  useEffect(() => {
    const userId = getSession()?.user.id;
    const doc = new Y.Doc();
    const persistence = userId ? new IndexeddbPersistence(docName(userId, pageId), doc) : null;
    const token = tokenSource();
    let socket: CollabStatus = "connecting";
    /** The server let us in on this socket and has not said otherwise since. */
    let accepted = false;
    /** The server refused us. Stays until it lets us in again. */
    let denied = false;
    /** The last permission check could not be made; a retry is on its way. */
    let unchecked = false;
    let serverUnsaved = false;
    /** The server lets us read only: nothing typed here is an edit of the page. */
    let viewer = false;
    let attempts = 0;
    let retry: ReturnType<typeof setTimeout> | undefined;
    /** Edits reach the server (and other people) right now. */
    const live = () => socket === "connected" && accepted;
    const publish = () => {
      if (denied) setStatus("denied");
      else if (socket !== "connected") setStatus(socket);
      else if (accepted) setStatus("connected");
      // An open socket the server has not let us in on is no connection to the page.
      else setStatus(unchecked ? "disconnected" : "connecting");
    };
    const keepForLater = () => {
      if (userId && provider.hasUnsyncedChanges) markPending(userId, pageId);
    };
    const setServerUnsaved = (value: boolean) => {
      serverUnsaved = value;
      setUnsaved(value);
    };

    /** Send a fresh token on the open socket. `resync`: the server forgot us, so start over. */
    const tryAgain = (resync: boolean) => {
      clearTimeout(retry);
      const delay = retryDelay(attempts);
      attempts += 1;
      retry = setTimeout(() => {
        // A new socket authenticates by itself when it opens.
        if (socket !== "connected") return;
        void provider.sendToken().then(() => {
          if (token.failed) return;
          if (resync) provider.startSync();
          // The server's request on an open connection is answered. Its next one must
          // not start with the wait this one had grown to: it has 20 seconds for an answer.
          else attempts = 0;
        });
      }, delay);
    };

    const provider: HocuspocusProvider = new HocuspocusProvider({
      url: collabUrl(),
      name: pageId,
      document: doc,
      token: token.get,
      onStatus: ({ status }) => {
        socket = status as CollabStatus;
        if (socket !== "connected") {
          accepted = false;
          unchecked = false;
          attempts = 0;
          clearTimeout(retry);
          setServerUnsaved(false);
          keepForLater();
        }
        publish();
      },
      onSynced: ({ state }) => {
        if (state && userId) {
          markKnown(userId, pageId);
          // Also for a page first opened just now: what is on screen is on this device.
          setLocalCopy(true);
        }
        if (state) setSynced(true);
      },
      onUnsyncedChanges: ({ number }) => {
        if (number === 0 && live() && provider.isSynced && !serverUnsaved && userId) clearPending(userId, pageId);
      },
      onAuthenticated: ({ scope }) => {
        accepted = true;
        denied = false;
        unchecked = false;
        attempts = 0;
        clearTimeout(retry);
        viewer = scope === "readonly";
        setReadOnly(viewer);
        // A read-only connection cannot save edits, so there is nothing left to push.
        if (viewer && userId) clearPending(userId, pageId);
        publish();
      },
      // The local copy is kept either way.
      onAuthenticationFailed: ({ reason }) => {
        if (token.failed && accepted) {
          // The server asked an open connection for a fresh token and we could not get
          // one. The connection still works; just answer as soon as we can.
          tryAgain(false);
          return;
        }
        accepted = false;
        if (!token.failed && reason === DENIED) denied = true;
        else {
          // Nobody said no: the token or the permission check failed on the way.
          unchecked = true;
          tryAgain(true);
        }
        keepForLater();
        publish();
      },
      onStateless: ({ payload }) => {
        try {
          const { type } = JSON.parse(payload) as { type: Notice | "save-failed" | "save-recovered" };
          if (type === "save-failed") {
            // The server has our edits in memory only. Keep the page on the list of
            // those to push, in case the server loses them before it can save. A viewer
            // has none, and must not be told about offline edits waiting to sync.
            setServerUnsaved(true);
            if (userId && !viewer) markPending(userId, pageId);
          } else if (type === "save-recovered") {
            setServerUnsaved(false);
            if (userId && live() && provider.isSynced && !provider.hasUnsyncedChanges) clearPending(userId, pageId);
          } else noticeRef.current(type);
        } catch {
          // ignore malformed relays
        }
      },
    });
    // Local edits that the server cannot see yet: remember the page so its copy is
    // pushed later even if this tab is closed first.
    const onUpdate = (_update: Uint8Array, origin: unknown) => {
      if (origin !== provider && origin !== persistence && !live() && userId) markPending(userId, pageId);
    };
    doc.on("update", onUpdate);
    if (persistence) {
      void persistence.whenSynced.then(() => {
        if (persistence._destroyed) return;
        const usable = !!userId && isKnown(userId, pageId);
        setLocalCopy(usable);
        if (usable) setSynced(true);
      });
    } else setLocalCopy(false);
    // The provider backs off between reconnect attempts; retry right away when the
    // browser says the network is back.
    const onOnline = () => void provider.connect();
    window.addEventListener("online", onOnline);
    openPages.add(pageId);
    setSession({ doc, provider });
    return () => {
      openPages.delete(pageId);
      window.removeEventListener("online", onOnline);
      clearTimeout(retry);
      doc.off("update", onUpdate);
      provider.destroy();
      void persistence?.destroy();
      doc.destroy();
      setSession(null);
      setSynced(false);
      setLocalCopy(null);
      setUnsaved(false);
      setStatus("connecting");
    };
  }, [pageId]);

  return { session, status, synced, readOnly, localCopy, unsaved };
}

export type CollabState = ReturnType<typeof useCollabSession>;

/** The banner text for a live page's connection, or "" when there is nothing to say. */
export function collabNotice(
  { status, localCopy, unsaved, readOnly }: Pick<CollabState, "status" | "localCopy"> & { unsaved?: boolean; readOnly?: boolean },
  online: boolean,
): string {
  if (status === "denied") return "You no longer have access to this page.";
  if (status === "connected") {
    if (!unsaved) return "";
    // A viewer has no edits of their own to be told about.
    if (readOnly) return "The server can't save changes to this page right now.";
    return "The server can't save changes right now. Your edits are kept on this device and are saved as soon as it can.";
  }
  if (!online || status === "disconnected") {
    if (localCopy === false) return "You're offline, and this page hasn't been opened on this device before, so there is no copy of it here yet.";
    return "You're offline. Edits are saved on this device and sync when you reconnect.";
  }
  return "Connecting…";
}

export function notify(session: CollabSession | null, notice: Notice): void {
  session?.provider.sendStateless(JSON.stringify({ type: notice }));
}

const COLORS = ["#e11d48", "#d97706", "#059669", "#0284c7", "#7c3aed", "#db2777", "#0d9488", "#4f46e5"];

export function colorFor(id: string): string {
  let hash = 0;
  for (const ch of id) hash = (hash * 31 + ch.charCodeAt(0)) | 0;
  return COLORS[Math.abs(hash) % COLORS.length]!;
}
