import { useEffect, useState } from "react";

import { IN_APP } from "./app";

/**
 * The address to put in front of links meant for other people and devices.
 *
 * In the browser that is the page's own origin. The phone apps are served by a relay
 * on the device itself (http://127.0.0.1:4713x), which nobody else can open, so there
 * the relay is asked which Ymer server it talks to. null while it is being asked, ""
 * when it could not be found out: show no link in either case.
 */
export function useShareOrigin(): string | null {
  const [origin, setOrigin] = useState<string | null>(IN_APP ? null : window.location.origin);
  useEffect(() => {
    if (!IN_APP) return;
    let active = true;
    fetch("/__ymer/server", { cache: "no-store" })
      .then((res) => {
        if (!res.ok) throw new Error("Server address unavailable");
        return res.json() as Promise<{ server: string | null }>;
      })
      .then(({ server }) => {
        if (active) setOrigin(server ? new URL(server).origin : "");
      })
      .catch(() => {
        if (active) setOrigin("");
      });
    return () => {
      active = false;
    };
  }, []);
  return origin;
}
