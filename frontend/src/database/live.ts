import { HocuspocusProvider } from "@hocuspocus/provider";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import * as Y from "yjs";

import { collabUrl } from "@/editor/collab";
import { collabToken } from "@/lib/api";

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
    const provider = new HocuspocusProvider({
      url: collabUrl(),
      name: "workspace-events:" + workspaceId,
      document: doc,
      token: collabToken,
      onAuthenticated: () => { if (active) { setConnected(true); refresh(); } },
      onStatus: ({ status }) => { if (active && status !== "connected") setConnected(false); },
      onAuthenticationFailed: () => { if (active) setConnected(false); },
      onStateless: ({ payload }) => { if (isDatabaseNotice(payload)) refresh(); },
    });
    // Refresh on tab focus even if the socket missed a change while suspended.
    const focus = () => { if (document.visibilityState === "visible") refresh(); };
    document.addEventListener("visibilitychange", focus);
    // Reauthenticate periodically so removed workspace members do not retain this channel.
    const reauth = setInterval(() => {
      provider.disconnect();
      void provider.connect();
    }, 60_000);
    return () => {
      active = false;
      clearInterval(reauth);
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", focus);
      provider.destroy();
      doc.destroy();
    };
  }, [workspaceId, userId, member, online, qc]);
  return connected && member && online;
}
