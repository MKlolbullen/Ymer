import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi, type Mock } from "vitest";

import { setSession } from "@/lib/session";
import { clearPending, markPending, pendingPages } from "@/offline/store";
import { syncPage, syncPendingPages, useBackgroundSync } from "@/offline/sync";

import { collabNotice, useCollabSession } from "./collab";

/** A stand-in for HocuspocusProvider: tests drive its callbacks and read what it was asked to do. */
type Config = {
  token: () => Promise<string>;
  onStatus?: (data: { status: string }) => void;
  onSynced?: (data: { state: boolean }) => void;
  onUnsyncedChanges?: (data: { number: number }) => void;
  onAuthenticated?: (data: { scope: string }) => void;
  onAuthenticationFailed?: (data: { reason: string }) => void;
  onStateless?: (data: { payload: string }) => void;
};
type FakeProvider = {
  config: Config;
  isSynced: boolean;
  hasUnsyncedChanges: boolean;
  isAuthenticated: boolean;
  sendToken: Mock<() => Promise<void>>;
  startSync: Mock<() => void>;
  destroy: Mock<() => void>;
};
const providers = vi.hoisted(() => [] as unknown[]);
const collabToken = vi.hoisted(() => vi.fn(async () => "token"));

vi.mock("@hocuspocus/provider", () => ({
  HocuspocusProvider: class {
    config: Config;
    isSynced = false;
    hasUnsyncedChanges = false;
    isAuthenticated = false;
    /** Like the real one: fetch a token, and report a failed fetch as a failed authentication. */
    sendToken = vi.fn(async () => {
      try {
        await this.config.token();
      } catch (error) {
        this.config.onAuthenticationFailed?.({ reason: `Failed to get token during sendToken(): ${error}` });
      }
    });
    startSync = vi.fn();
    connect = vi.fn();
    destroy = vi.fn();
    constructor(config: Config) {
      this.config = config;
      providers.push(this);
    }
  },
}));
vi.mock("y-indexeddb", () => ({
  IndexeddbPersistence: class {
    whenSynced = Promise.resolve();
    _destroyed = false;
    destroy = async () => {
      this._destroyed = true;
    };
  },
}));
vi.mock("@/lib/api", () => ({ collabToken }));

const user = { id: "u1", email: "a@example.com", display_name: "Ada" };
const latest = () => providers.at(-1) as FakeProvider;

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  providers.length = 0;
  collabToken.mockReset();
  collabToken.mockResolvedValue("token");
  setSession({ user }, { broadcast: false });
  clearPending("u1", "p1");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function open() {
  const notices: string[] = [];
  const hook = renderHook(() => useCollabSession("p1", (notice) => notices.push(notice)));
  const provider = latest();
  const fire = (run: (config: Config) => void) => act(() => run(provider.config));
  return { hook, provider, notices, fire };
}

test("the page counts as connected once the server lets the user in, not when the socket opens", () => {
  const { hook, fire } = open();
  expect(hook.result.current.status).toBe("connecting");
  fire((c) => c.onStatus?.({ status: "connected" }));
  expect(hook.result.current.status).toBe("connecting");
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));
  expect(hook.result.current.status).toBe("connected");
});

test("a permission check that could not be made is retried and never shown as lost access", async () => {
  const { hook, provider, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  provider.hasUnsyncedChanges = true;
  fire((c) => c.onAuthenticationFailed?.({ reason: "backend-unavailable" }));

  expect(hook.result.current.status).toBe("disconnected");
  expect(collabNotice(hook.result.current, true)).toMatch(/saved on this device/);
  // Edits typed meanwhile exist only here, so the page is on the list to push later.
  expect(pendingPages("u1")).toEqual(["p1"]);

  // It asks again on the same socket, a little later each time.
  expect(provider.sendToken).not.toHaveBeenCalled();
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(1);
  expect(provider.startSync).toHaveBeenCalledTimes(1);
  fire((c) => c.onAuthenticationFailed?.({ reason: "backend-unavailable" }));
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(1);
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);

  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));
  expect(hook.result.current.status).toBe("connected");
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);
});

test("a token that could not be fetched is not a refusal either", async () => {
  collabToken.mockRejectedValue(new TypeError("Failed to fetch"));
  const { hook, provider, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  await act(() => provider.sendToken()); // what the provider does when its socket opens
  expect(hook.result.current.status).toBe("disconnected");

  collabToken.mockResolvedValue("token");
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);
  expect(provider.startSync).toHaveBeenCalledTimes(1);
});

test("a refusal shows as lost access until the server lets the user in again", () => {
  const { hook, provider, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticationFailed?.({ reason: "permission-denied" }));
  expect(hook.result.current.status).toBe("denied");
  expect(collabNotice(hook.result.current, true)).toMatch(/no longer have access/);
  expect(provider.sendToken).not.toHaveBeenCalled();

  // The socket reconnecting changes nothing; being let in does.
  fire((c) => c.onStatus?.({ status: "disconnected" }));
  fire((c) => c.onStatus?.({ status: "connected" }));
  expect(hook.result.current.status).toBe("denied");
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));
  expect(hook.result.current.status).toBe("connected");
  expect(collabNotice(hook.result.current, true)).toBe("");
});

test("a page first opened in this tab has a copy on this device once it has synced", async () => {
  const hook = renderHook(() => useCollabSession("p-new", () => {}));
  const fire = (run: (config: Config) => void) => act(() => run(latest().config));
  await act(async () => {}); // IndexedDB answers: this page was never synced here
  expect(hook.result.current.localCopy).toBe(false);
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));
  fire((c) => c.onSynced?.({ state: true }));

  // The server becomes unreachable: what is on screen is on this device and stays editable.
  fire((c) => c.onStatus?.({ status: "disconnected" }));
  expect(hook.result.current.localCopy).toBe(true);
  expect(collabNotice(hook.result.current, true)).toMatch(/saved on this device/);
});

test("failing to answer the server's request for a fresh token keeps the page connected and answers later", async () => {
  const { hook, provider, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));

  collabToken.mockRejectedValue(new TypeError("Failed to fetch"));
  await act(() => provider.sendToken()); // the server asked; the API is down for a moment
  expect(hook.result.current.status).toBe("connected");

  collabToken.mockResolvedValue("token");
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);
  // The connection was never lost, so there is nothing to sync from scratch.
  expect(provider.startSync).not.toHaveBeenCalled();
});

test("edits made before the server has let the user in are remembered for later", () => {
  const { hook, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticationFailed?.({ reason: "backend-unavailable" }));
  act(() => hook.result.current.session!.doc.getText("t").insert(0, "typed while waiting"));
  expect(pendingPages("u1")).toEqual(["p1"]);
});

test("the server saying it cannot save keeps the page pending until it says it can", () => {
  const { hook, provider, notices, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));
  provider.isSynced = true;

  fire((c) => c.onStateless?.({ payload: '{"type":"save-failed"}' }));
  expect(hook.result.current.unsaved).toBe(true);
  expect(collabNotice(hook.result.current, true)).toMatch(/can't save changes right now/);
  expect(pendingPages("u1")).toEqual(["p1"]);
  // The server acknowledging an edit does not mean it is stored.
  fire((c) => c.onUnsyncedChanges?.({ number: 0 }));
  expect(pendingPages("u1")).toEqual(["p1"]);

  fire((c) => c.onStateless?.({ payload: '{"type":"save-recovered"}' }));
  expect(hook.result.current.unsaved).toBe(false);
  expect(collabNotice(hook.result.current, true)).toBe("");
  expect(pendingPages("u1")).toEqual([]);
  // Neither message is a "comments changed" style notice for the page.
  expect(notices).toEqual([]);
  fire((c) => c.onStateless?.({ payload: '{"type":"comments-changed"}' }));
  expect(notices).toEqual(["comments-changed"]);
});

test("a viewer is told the server cannot save without a word about edits of their own", () => {
  const { hook, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticated?.({ scope: "readonly" }));
  fire((c) => c.onStateless?.({ payload: '{"type":"save-failed"}' }));
  expect(hook.result.current.readOnly).toBe(true);
  expect(collabNotice(hook.result.current, true)).toBe("The server can't save changes to this page right now.");
  // Nor does their device list the page as having edits waiting to sync.
  expect(pendingPages("u1")).toEqual([]);
});

test("after a token request was answered late, the next one is answered quickly again", async () => {
  const { provider, fire } = open();
  fire((c) => c.onStatus?.({ status: "connected" }));
  fire((c) => c.onAuthenticated?.({ scope: "read-write" }));

  // The server asks for a fresh token; fetching it fails three times, then works.
  collabToken.mockRejectedValue(new TypeError("Failed to fetch"));
  await act(() => provider.sendToken());
  await act(() => vi.advanceTimersByTimeAsync(1000));
  await act(() => vi.advanceTimersByTimeAsync(2000));
  collabToken.mockResolvedValue("token");
  await act(() => vi.advanceTimersByTimeAsync(4000));
  expect(provider.sendToken).toHaveBeenCalledTimes(4);

  // The server waits 20 seconds for an answer. A minute later one failed fetch must not
  // be followed by a wait that had grown during the earlier trouble (8 seconds here).
  collabToken.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await act(() => provider.sendToken());
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(6);
});

// --- Background sync of pages that are not open (offline/sync.ts) ------------------------

async function backgroundSync(answer: (config: Config) => void) {
  vi.useRealTimers();
  const result = syncPage("u1", "p2");
  await vi.waitFor(() => expect(providers.length).toBe(1));
  answer(latest().config);
  return result;
}

test("background sync treats a refusal as final and everything else as try again later", async () => {
  expect(await backgroundSync((c) => c.onAuthenticationFailed?.({ reason: "permission-denied" }))).toBe("denied");
  providers.length = 0;
  expect(await backgroundSync((c) => c.onAuthenticationFailed?.({ reason: "backend-unavailable" }))).toBe("unavailable");
});

test("background sync keeps a page pending while the server says it cannot save it", async () => {
  // The collab service has the edits then, but only in memory: if it dies before a save
  // works, this device must still know it has something to push.
  const synced = (c: Config) => {
    latest().isSynced = true;
    c.onUnsyncedChanges?.({ number: 0 });
  };
  expect(
    await backgroundSync((c) => {
      c.onStateless?.({ payload: '{"type":"save-failed"}' });
      synced(c);
    }),
  ).toBe("unavailable");
  // The notice may also come just after the sync is done.
  providers.length = 0;
  expect(
    await backgroundSync((c) => {
      synced(c);
      c.onStateless?.({ payload: '{"type":"save-failed"}' });
    }),
  ).toBe("unavailable");
  // Saving works again before the sync is done, or another notice came by: nothing is wrong.
  providers.length = 0;
  expect(
    await backgroundSync((c) => {
      c.onStateless?.({ payload: '{"type":"save-failed"}' });
      c.onStateless?.({ payload: '{"type":"save-recovered"}' });
      c.onStateless?.({ payload: '{"type":"comments-changed"}' });
      c.onStateless?.({ payload: "not json" });
      synced(c);
    }),
  ).toBe("synced");

  markPending("u1", "p2");
  providers.length = 0;
  const run = syncPendingPages("u1");
  await vi.waitFor(() => expect(providers.length).toBe(1));
  latest().config.onStateless?.({ payload: '{"type":"save-failed"}' });
  synced(latest().config);
  await run;
  expect(pendingPages("u1")).toEqual(["p2"]);
  clearPending("u1", "p2");
});

test("background sync does not take a failed token fetch for a refusal", async () => {
  vi.useRealTimers();
  collabToken.mockRejectedValue(new TypeError("Failed to fetch"));
  const result = syncPage("u1", "p2");
  await vi.waitFor(() => expect(providers.length).toBe(1));
  await latest().sendToken();
  expect(await result).toBe("unavailable");
});

test("a page whose sync could not be checked stays on the pending list", async () => {
  vi.useRealTimers();
  markPending("u1", "p2");
  const run = syncPendingPages("u1");
  await vi.waitFor(() => expect(providers.length).toBe(1));
  latest().config.onAuthenticationFailed?.({ reason: "backend-unavailable" });
  await run;
  expect(pendingPages("u1")).toEqual(["p2"]);

  providers.length = 0;
  const again = syncPendingPages("u1");
  await vi.waitFor(() => expect(providers.length).toBe(1));
  latest().config.onAuthenticationFailed?.({ reason: "permission-denied" });
  await again;
  expect(pendingPages("u1")).toEqual([]);
});

/** The server took everything this device had; a moment later the sync counts as done. */
async function answerSynced(unsaved: boolean) {
  const provider = latest();
  if (unsaved) provider.config.onStateless?.({ payload: '{"type":"save-failed"}' });
  provider.isSynced = true;
  provider.config.onUnsyncedChanges?.({ number: 0 });
  await act(() => vi.advanceTimersByTimeAsync(300));
}

test("a page left pending while the browser stays online is tried again by itself", async () => {
  markPending("u1", "p2");
  const hook = renderHook(() => useBackgroundSync("u1"));
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(providers.length).toBe(1);
  // The collab service has the edits but cannot save them right now.
  await answerSynced(true);
  expect(pendingPages("u1")).toEqual(["p2"]);

  // No restart and no `online` event: the app has been open and online all along. The
  // server has saved the page meanwhile, so the next try takes it off the list.
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(providers.length).toBe(2);
  await answerSynced(false);
  expect(pendingPages("u1")).toEqual([]);

  // With nothing pending, nothing connects.
  await act(() => vi.advanceTimersByTimeAsync(10 * 60_000));
  expect(providers.length).toBe(2);

  // A page that lands on the list later (the server told an open page it cannot save,
  // and the page was closed) is picked up as well.
  markPending("u1", "p3");
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(providers.length).toBe(3);
  await answerSynced(false);
  expect(pendingPages("u1")).toEqual([]);

  hook.unmount();
  markPending("u1", "p2");
  await act(() => vi.advanceTimersByTimeAsync(10 * 60_000));
  expect(providers.length).toBe(3);
  clearPending("u1", "p2");
});

test("pending pages are tried when the app comes back to the front", async () => {
  // A phone suspends the app in the background, timers included.
  markPending("u1", "p2");
  const hook = renderHook(() => useBackgroundSync("u1"));
  await act(() => vi.advanceTimersByTimeAsync(0));
  await answerSynced(true);
  expect(providers.length).toBe(1);

  const visibility = vi.spyOn(document, "visibilityState", "get");
  visibility.mockReturnValue("hidden");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(providers.length).toBe(1);
  visibility.mockReturnValue("visible");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(providers.length).toBe(2);
  await answerSynced(false);
  expect(pendingPages("u1")).toEqual([]);
  visibility.mockRestore();
  hook.unmount();
});

test("an edit made while a background sync of the page is under way keeps the page pending", async () => {
  // The background run loads the page's local copy and connects for it.
  markPending("u1", "p1");
  const run = syncPendingPages("u1");
  await act(() => vi.advanceTimersByTimeAsync(0));
  const background = latest();

  // Before the server has answered it, the user opens the page, types while the page is
  // still connecting, and closes it again: that edit is only in this device's copy.
  const { hook, provider } = open();
  act(() => hook.result.current.session!.doc.getText("t").insert(0, "late edit"));
  provider.hasUnsyncedChanges = true;
  hook.unmount();

  // The background run then finishes with the copy it loaded, which lacks the edit.
  background.isSynced = true;
  background.config.onUnsyncedChanges?.({ number: 0 });
  await act(() => vi.advanceTimersByTimeAsync(300));
  await run;
  expect(pendingPages("u1")).toEqual(["p1"]);

  // The next run loads the copy with the edit in it and pushes that.
  const again = syncPendingPages("u1");
  await act(() => vi.advanceTimersByTimeAsync(0));
  latest().isSynced = true;
  latest().config.onUnsyncedChanges?.({ number: 0 });
  await act(() => vi.advanceTimersByTimeAsync(300));
  await again;
  expect(pendingPages("u1")).toEqual([]);
});
