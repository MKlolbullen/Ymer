import { HocuspocusProvider } from "@hocuspocus/provider";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import * as Y from "yjs";

import { collabUrl, DENIED, retryDelay, tokenSource } from "@/editor/collab";

export function invalidateWorkspaceDatabases(qc: QueryClient, workspaceId: string): void {
  // Relations, rollups and embedded charts may depend on any database in this workspace.
  for (const prefix of ["rows", "row", "database", "row-body", "pages", "dashboard"]) {
    void qc.invalidateQueries({ queryKey: [prefix, workspaceId] });
  }
}

export function isDatabaseNotice(payload: string): boolean {
  return payload === '{"type":"database-changed"}';
}

/** One read-only event connection per mounted workspace. Never persist its Y.Doc. */
export function useWorkspaceDatabaseEvents(workspaceId: string, userId: string | undefined, member: boolean, online: boolean): boolean {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    setConnected(false);
    if (!member || !online || !userId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const doc = new Y.Doc();
    const refresh = () => {
      if (!active || timer !== undefined) return;
      timer = setTimeout(() => {
        timer = undefined;
        if (active) invalidateWorkspaceDatabases(qc, workspaceId);
      }, 100);
    };
    const token = tokenSource();
    let open = false;
    /** The service let us in on this socket and has not said otherwise since. */
    let accepted = false;
    let attempts = 0;
    let retry: ReturnType<typeof setTimeout> | undefined;
    // The provider sends a token when its socket opens and when the service asks for
    // one, and never again by itself. So when that could not be done (the token could
    // not be fetched, or the service could not ask the API), send one a little later.
    const tryAgain = () => {
      clearTimeout(retry);
      retry = setTimeout(() => {
        if (!open) return;
        const startOver = !accepted;
        void provider.sendToken().then(() => {
          if (token.failed) return;
          if (startOver) provider.startSync();
          else attempts = 0;
        });
      }, retryDelay(attempts));
      attempts += 1;
    };
    const provider: HocuspocusProvider = new HocuspocusProvider({
      url: collabUrl(),
      name: "workspace-events:" + workspaceId,
      document: doc,
      token: token.get,
      onAuthenticated: () => {
        accepted = true;
        attempts = 0;
        clearTimeout(retry);
        if (active) { setConnected(true); refresh(); }
      },
      onStatus: ({ status }) => {
        open = status === "connected";
        if (open) return;
        // A new socket authenticates by itself when it opens.
        accepted = false;
        attempts = 0;
        clearTimeout(retry);
        if (active) setConnected(false);
      },
      onAuthenticationFailed: ({ reason }) => {
        // The service asks an open connection for a fresh token now and then. Failing to
        // fetch one says nothing about access: the connection stays as it is, and the
        // answer is sent as soon as it can be.
        if (token.failed && accepted) return tryAgain();
        accepted = false;
        if (active) setConnected(false);
        // A refusal is final for this socket. Anything else is worth another try.
        if (token.failed || reason !== DENIED) tryAgain();
        else clearTimeout(retry);
      },
      onStateless: ({ payload }) => { if (isDatabaseNotice(payload)) refresh(); },
    });
    // Refresh on tab focus even if the socket missed a change while suspended.
    const focus = () => { if (document.visibilityState === "visible") refresh(); };
    document.addEventListener("visibilitychange", focus);
    // Removed workspace members do not keep this channel: the collab service asks every
    // open connection for a fresh token about once a minute and closes it when the API
    // refuses.
    return () => {
      active = false;
      clearTimeout(timer);
      clearTimeout(retry);
      document.removeEventListener("visibilitychange", focus);
      provider.destroy();
      doc.destroy();
    };
  }, [workspaceId, userId, member, online, qc]);
  return connected && member && online;
}
