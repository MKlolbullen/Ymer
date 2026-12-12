/**
 * Whether this build runs inside the Ymer phone apps (desktop/, built with
 * VITE_YMER_APP=mobile). There the app is served by the app's own relay, which also
 * keeps offline copies of API reads, so the service worker is off, and the relay's
 * server picker lives at /__ymer/.
 */
export const IN_APP = import.meta.env.VITE_YMER_APP === "mobile";

/** The relay's page for choosing another Ymer server. */
export const CHANGE_SERVER_URL = "/__ymer/?change=1";

/**
 * `url` as the phone apps' web view should load it.
 *
 * The server signs file URLs for its public address
 * (http://ymer.lan:8080/ymer-files/…?X-Amz-…). The phone apps' web view must not
 * load those itself: Android allows plain http only to the app's relay on
 * 127.0.0.1, and iOS only to local names. A file URL on the chosen server becomes a
 * relay path instead; the relay asks the same server for the same path and query
 * under the same Host, so the signature still matches. URLs on any other origin are
 * left alone: the relay could only send them to the chosen server, under the wrong Host.
 */
export function viaRelay(url: string, server: string | null): string {
  if (!server) return url;
  try {
    const file = new URL(url);
    if (!/^https?:$/.test(file.protocol) || !file.pathname.startsWith("/ymer-files/")) return url;
    if (file.origin !== new URL(server).origin) return url;
    return file.pathname + file.search;
  } catch {
    return url;
  }
}

let chosenServer: Promise<string | null> | undefined;

/** A stored file's URL ready to render or open; unchanged outside the phone apps. */
export async function appFileUrl(url: string): Promise<string> {
  if (!IN_APP) return url;
  chosenServer ??= fetch("/__ymer/server", { cache: "no-store" })
    .then((res) => (res.ok ? (res.json() as Promise<{ server: string | null }>) : { server: null }))
    .then(({ server }) => server, () => null);
  const server = await chosenServer;
  // Ask again next time rather than keep a failed answer; changing the server
  // reloads the app, which starts this over.
  if (!server) chosenServer = undefined;
  return viaRelay(url, server);
}
