import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { retryOfflineCleanup, useSession } from "@/lib/auth";
import { queryClient } from "@/lib/queryClient";
import { getSession, setCsrfToken, setSession } from "@/lib/session";
import { markPending, pendingPages } from "@/offline/store";

import { OfflineCleanupWarning, SignOutButton } from "./SignOutButton";

const alice = { id: "alice", email: "alice@example.com", display_name: "Alice" };
const json = (body: unknown, status: number) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(async () => {
  vi.stubGlobal("indexedDB", {
    databases: async () => [],
    deleteDatabase: () => {
      const request = {} as { onsuccess?: () => void };
      queueMicrotask(() => request.onsuccess?.());
      return request;
    },
  });
  vi.stubGlobal("caches", { delete: async () => true, has: async () => false });
  await retryOfflineCleanup();
  setSession({ user: alice });
  setCsrfToken("alice-csrf");
});

afterEach(() => {
  cleanup();
  setSession(null);
  queryClient.clear();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test.each([503, 403])("HTTP %s sign-out failure is caught and offers safe recovery", async (status) => {
  const fetch = vi.fn(async () => json({ message: "Sensitive internal error: should not be displayed" }, status));
  vi.stubGlobal("fetch", fetch);
  render(<SignOutButton online pendingCount={0} />);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));

  const error = await screen.findByRole("alert");
  expect(error.textContent).toContain("You are still signed in");
  expect(error.textContent).toContain(status === 403 ? "Reload this page" : "try again");
  expect(error.textContent).not.toContain("Sensitive internal error");
  expect(getSession()?.user).toEqual(alice);
  expect((screen.getByRole("button", { name: "Sign out" }) as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  await screen.findByRole("alert");
});

test("cancelling the pending-offline-edits warning makes no logout request", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  render(<SignOutButton online pendingCount={2} />);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(confirm).toHaveBeenCalledWith("2 pages have offline edits that have not synced yet. Signing out deletes them. Sign out anyway?");
  expect(fetch).not.toHaveBeenCalled();
  expect(getSession()?.user).toEqual(alice);
});

test("confirming the pending-edit warning allows logout", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<SignOutButton online pendingCount={1} />);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(getSession()).toBeNull());
});

test("sign out is disabled offline", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  render(<SignOutButton online={false} pendingCount={0} />);
  const button = screen.getByRole("button", { name: "Sign out" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  expect(button.title).toBe("Reconnect to sign out");
  fireEvent.click(button);
  expect(fetch).not.toHaveBeenCalled();
});

test("a pending sign-out request disables duplicate submissions", async () => {
  let finish!: (response: Response) => void;
  const response = new Promise<Response>((resolve) => { finish = resolve; });
  const fetch = vi.fn(() => response);
  vi.stubGlobal("fetch", fetch);
  render(<SignOutButton online pendingCount={0} />);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  const pending = screen.getByRole("button", { name: "Signing out…" }) as HTMLButtonElement;
  expect(pending.disabled).toBe(true);
  fireEvent.click(pending);
  expect(fetch).toHaveBeenCalledTimes(1);
  finish(json({ message: "Unavailable" }, 503));
  await screen.findByRole("alert");
});

test("blocked device cleanup stays visible after server logout unmounts the account UI, and can be retried", async () => {
  let blocked = true;
  vi.stubGlobal("indexedDB", {
    databases: async () => [{ name: "ymer-doc:alice:draft" }],
    deleteDatabase: () => {
      const request = {} as { onsuccess?: () => void; onblocked?: () => void };
      queueMicrotask(() => blocked ? request.onblocked?.() : request.onsuccess?.());
      return request;
    },
  });
  markPending(alice.id, "draft");
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
  function Account() {
    const session = useSession();
    return <>{session && <SignOutButton online pendingCount={1} />}<OfflineCleanupWarning /></>;
  }
  render(<Account />);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  const warning = await screen.findByRole("alert");
  expect(warning.textContent).toContain("Device cleanup did not finish");
  expect(warning.textContent).toContain("Close other Ymer tabs");
  expect(getSession()).toBeNull();
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  expect(pendingPages(alice.id)).toEqual(["draft"]);
  blocked = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry device cleanup" }));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(pendingPages(alice.id)).toEqual([]);
});
