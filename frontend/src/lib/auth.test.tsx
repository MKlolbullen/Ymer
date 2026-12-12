import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { isKnown, markPending, pendingPages, wipeOfflineData } from "@/offline/store";
import * as offlineStore from "@/offline/store";

import { api, loadSession } from "./api";
import { login, logout, register, useSession } from "./auth";
import { keys, useWorkspaces } from "./queries";
import { queryClient } from "./queryClient";
import { getCsrfToken, getSession, rememberedUser, setCsrfToken, setSession, subscribe } from "./session";

const alice = { id: "alice", email: "alice@example.com", display_name: "Alice" };
const bob = { id: "bob", email: "bob@example.com", display_name: "Bob" };
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const cacheDelete = vi.fn(async () => true);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

beforeEach(async () => {
  vi.stubGlobal("indexedDB", {
    databases: async () => [],
    deleteDatabase: () => {
      const request = {} as { onsuccess?: () => void };
      queueMicrotask(() => request.onsuccess?.());
      return request;
    },
  });
  vi.stubGlobal("caches", { delete: cacheDelete, has: async () => false });
  await wipeOfflineData();
  setSession(null);
  queryClient.clear();
  localStorage.clear();
  cacheDelete.mockClear();
});

afterEach(() => {
  cleanup();
  setSession(null);
  queryClient.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function Workspaces() {
  const workspaces = useWorkspaces();
  return <div>{workspaces.data?.map((workspace) => workspace.name).join(", ") ?? "Fetching workspaces"}</div>;
}

function Account() {
  const session = useSession();
  return session ? <><span>{session.user.display_name}</span><Workspaces /></> : <span>Signed out</span>;
}

function AccountClient() {
  const session = useSession();
  return <QueryClientProvider client={queryClient} key={session?.user.id ?? "signed-out"}><Account /></QueryClientProvider>;
}

test("Alice's fresh workspaces cannot be served to Bob after logout and login without a reload", async () => {
  let user = alice;
  const fetch = vi.fn(async (url: string) => {
    if (url.endsWith("/auth/login")) return json({ user, csrf_token: `${user.id}-csrf` });
    if (url.endsWith("/auth/logout")) return new Response(null, { status: 204 });
    if (url.endsWith("/workspaces")) return json({ workspaces: [{ id: `${user.id}-workspace`, name: `${user.display_name}'s private workspace` }] });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal("fetch", fetch);

  await login(alice.email, "password");
  render(<AccountClient />);
  await screen.findByText("Alice's private workspace");
  expect(queryClient.getQueryData(keys.workspaces)).toBeTruthy();

  await act(async () => { await logout(); });
  expect(screen.queryByText("Alice's private workspace")).toBeNull();
  expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
  user = bob;
  await act(async () => { await login(bob.email, "password"); });
  await screen.findByText("Bob's private workspace");
  expect(screen.queryByText("Alice's private workspace")).toBeNull();
  expect(fetch.mock.calls.filter(([url]) => url.endsWith("/workspaces"))).toHaveLength(2);
});

test.each(["login", "register", "loadSession"] as const)("%s clears account state before subscribers observe Bob", async (method) => {
  setSession({ user: alice });
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  vi.stubGlobal("fetch", vi.fn(async () => json({ user: bob, csrf_token: "bob-csrf" })));
  const observations: unknown[] = [];
  const stop = subscribe(() => {
    if (getSession()?.user.id === bob.id) observations.push(queryClient.getQueryData(keys.workspaces));
  });
  try {
    if (method === "login") await login(bob.email, "password");
    else if (method === "register") await register(bob.email, "password", bob.display_name);
    else await loadSession();
    expect(getSession()?.user).toEqual(bob);
    expect(observations).toEqual([undefined]);
  } finally {
    stop();
  }
});

test.each(["logout", "login"] as const)("%s cancels in-flight queries even when their transport ignores cancellation", async (method) => {
  setSession({ user: alice });
  const late = deferred<Response>();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url.endsWith("/workspaces")) return late.promise;
    if (url.endsWith("/auth/logout")) return new Response(null, { status: 204 });
    return json({ user: bob, csrf_token: "bob-csrf" });
  }));
  const oldRequest = queryClient.fetchQuery({
    queryKey: keys.workspaces,
    // The existing workspaces query deliberately does not consume AbortSignal either.
    queryFn: () => api<{ workspaces: string[] }>("/workspaces"),
  }).catch((error: unknown) => error);
  if (method === "logout") await logout();
  else await login(bob.email, "password");
  const cancelled = await oldRequest;
  expect(cancelled).toBeInstanceOf(Error);

  // Reuse the identical key for the next account before Alice's response arrives.
  queryClient.setQueryData(keys.workspaces, ["Bob's private data"]);
  late.resolve(json({ workspaces: ["Alice's late private data"] }));
  await late.promise;
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(queryClient.getQueryData(keys.workspaces)).toEqual(["Bob's private data"]);
  expect(queryClient.isFetching()).toBe(0);
});

test.each([
  [503, "Service unavailable"],
  [403, "CSRF token is missing or invalid"],
] as const)("logout HTTP %s retains session, CSRF, cached data and pending edits", async (status, message) => {
  setSession({ user: alice });
  setCsrfToken("alice-csrf");
  markPending(alice.id, "draft");
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  const fetch = vi.fn(async () => json({ message }, status));
  vi.stubGlobal("fetch", fetch);

  await expect(logout()).rejects.toMatchObject({ status });
  expect(getSession()?.user).toEqual(alice);
  expect(rememberedUser()).toEqual(alice);
  expect(getCsrfToken()).toBe("alice-csrf");
  expect(queryClient.getQueryData(keys.workspaces)).toEqual(["Alice's private data"]);
  expect(pendingPages(alice.id)).toEqual(["draft"]);
  expect(cacheDelete).not.toHaveBeenCalled();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("a network failure during logout retains the session and its local data", async () => {
  setSession({ user: alice });
  setCsrfToken("alice-csrf");
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
  await expect(logout()).rejects.toThrow("Failed to fetch");
  expect(getSession()?.user).toEqual(alice);
  expect(getCsrfToken()).toBe("alice-csrf");
  expect(queryClient.getQueryData(keys.workspaces)).toEqual(["Alice's private data"]);
  expect(cacheDelete).not.toHaveBeenCalled();
});

test("login does not expose Bob if offline cleanup rejects", async () => {
  setSession({ user: alice });
  vi.stubGlobal("fetch", vi.fn(async () => json({ user: bob, csrf_token: "bob-csrf" })));
  vi.spyOn(offlineStore, "wipeOfflineData").mockRejectedValueOnce(new Error("Device cleanup failed"));
  await expect(login(bob.email, "password")).rejects.toThrow("Device cleanup failed");
  expect(getSession()).toBeNull();
});

test("logout propagates cleanup rejection after clearing the revoked local session and queries", async () => {
  setSession({ user: alice });
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
  vi.spyOn(offlineStore, "wipeOfflineData").mockRejectedValueOnce(new Error("Device cleanup failed"));
  await expect(logout()).rejects.toThrow("Device cleanup failed");
  expect(getSession()).toBeNull();
  expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
});

test("successful logout clears queries, mutation state, remembered identity and offline data", async () => {
  setSession({ user: alice });
  setCsrfToken("alice-csrf");
  markPending(alice.id, "draft");
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  queryClient.getMutationCache().build(queryClient, { mutationFn: async () => "private result" });
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));

  await logout();
  expect(getSession()).toBeNull();
  expect(rememberedUser()).toBeNull();
  expect(getCsrfToken()).toBeNull();
  expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
  expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
  expect(pendingPages(alice.id)).toEqual([]);
  expect(isKnown(alice.id, "draft")).toBe(false);
  expect(cacheDelete).toHaveBeenCalledWith("ymer-api");
});

test("same-user session refresh keeps usable cached data", async () => {
  setSession({ user: alice });
  queryClient.setQueryData(keys.workspaces, ["Alice's private data"]);
  vi.stubGlobal("fetch", vi.fn(async () => json({ user: alice, csrf_token: "new-csrf" })));
  await loadSession();
  expect(queryClient.getQueryData(keys.workspaces)).toEqual(["Alice's private data"]);
  await waitFor(() => expect(getCsrfToken()).toBe("new-csrf"));
});

test("a late mutation callback cannot repopulate the next account's client", async () => {
  setSession({ user: alice });
  const aliceClient = queryClient;
  const late = deferred<string[]>();
  const mutation = aliceClient.getMutationCache().build(aliceClient, {
    mutationFn: () => late.promise,
    onSuccess: (data) => { aliceClient.setQueryData(keys.workspaces, data); },
  });
  const completion = mutation.execute(undefined);
  vi.stubGlobal("fetch", vi.fn(async () => json({ user: bob, csrf_token: "bob-csrf" })));
  await login(bob.email, "password");
  expect(queryClient).not.toBe(aliceClient);
  queryClient.setQueryData(keys.workspaces, ["Bob's private data"]);
  late.resolve(["Alice's late mutation result"]);
  await completion;
  expect(queryClient.getQueryData(keys.workspaces)).toEqual(["Bob's private data"]);
});

test("a refusal the server names keeps its reason", async () => {
  // Two refusals can share a status: the deploy panel tells a take-down refused because
  // a deploy is running from one the app's server did not answer by this.
  setSession({ user: alice });
  const body = { error: "Conflict", message: "A deploy is running.", reason: "deploy_running" };
  vi.stubGlobal("fetch", vi.fn(async () => json(body, 409)));
  await expect(api("/workspaces/ws/factories/page/deploy", { method: "DELETE" })).rejects.toMatchObject({
    status: 409,
    message: "A deploy is running.",
    reason: "deploy_running",
  });
});
