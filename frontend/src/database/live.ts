import { HocuspocusProvider } from "@hocuspocus/provider";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import * as Y from "yjs";

import { collabUrl, tokenSource } from "@/editor/collab";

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
    const provider = new HocuspocusProvider({
      url: collabUrl(),
      name: "workspace-events:" + workspaceId,
      document: doc,
      token: token.get,
      onAuthenticated: () => { if (active) { setConnected(true); refresh(); } },
      onStatus: ({ status }) => { if (active && status !== "connected") setConnected(false); },
      // The service asks an open connection for a fresh token now and then. Failing to
      // fetch one says nothing about access: the connection stays as it is.
      onAuthenticationFailed: () => { if (active && !token.failed) setConnected(false); },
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
      document.removeEventListener("visibilitychange", focus);
      provider.destroy();
      doc.destroy();
    };
  }, [workspaceId, userId, member, online, qc]);
  return connected && member && online;
}
