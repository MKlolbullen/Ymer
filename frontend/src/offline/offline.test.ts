import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { collabNotice } from "@/editor/collab";
import { loadSession } from "@/lib/api";
import { getSession, getStatus, rememberedUser, setSession } from "@/lib/session";

import {
  clearPending,
  docName,
  isKnown,
  markKnown,
  markPending,
  pendingPages,
  wipeOfflineData,
} from "./store";

const user = { id: "u1", email: "a@example.com", display_name: "Ada" };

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
  await wipeOfflineData();
  localStorage.clear();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("pending pages are remembered per user and cleared once synced", () => {
  markPending("u1", "p1");
  markPending("u1", "p1");
  markPending("u2", "p9");
  expect(pendingPages("u1")).toEqual(["p1"]);
  // A page with offline edits counts as known: its local copy is a real starting point.
  expect(isKnown("u1", "p1")).toBe(true);
  clearPending("u1", "p1");
  expect(pendingPages("u1")).toEqual([]);
  expect(isKnown("u1", "p1")).toBe(true);
  expect(pendingPages("u2")).toEqual(["p9"]);
  clearPending("u2", "p9");
  expect(docName("u1", "p1")).toBe("ymer-doc:u1:p1");
});

test("signing in as someone else wipes the other users' offline data, signing out wipes all", async () => {
  const deleted: string[] = [];
  vi.stubGlobal("indexedDB", {
    databases: async () => [],
    deleteDatabase: (name: string) => {
      deleted.push(name);
      const request = {} as { onsuccess?: () => void };
      setTimeout(() => request.onsuccess?.());
      return request;
    },
  });
  const cacheDelete = vi.fn(async () => true);
  vi.stubGlobal("caches", { delete: cacheDelete, has: async () => false });

  markKnown("u3", "p1");
  markPending("u4", "p2");
  await wipeOfflineData({ keepUser: "u3" });
  expect(deleted).toContain("ymer-doc:u4:p2");
  expect(deleted.filter((name) => name.startsWith("ymer-doc:u3:"))).toEqual([]);
  expect(isKnown("u3", "p1")).toBe(true);
  expect(pendingPages("u4")).toEqual([]);
  expect(cacheDelete).toHaveBeenCalledWith("ymer-api");

  deleted.length = 0;
  await wipeOfflineData();
  expect(deleted).toEqual(["ymer-doc:u3:p1"]);
  expect(isKnown("u3", "p1")).toBe(false);
});

test("without a network the app starts as the user last signed in here", async () => {
  setSession({ user });
  expect(rememberedUser()).toEqual(user);
  vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
  setSession(null, { broadcast: false });
  // setSession(null) forgets the user (an explicit sign-out), so remember them again.
  localStorage.setItem("ymer.user", JSON.stringify(user));
  expect(await loadSession()).toEqual({ user });
  expect(getSession()).toEqual({ user });
  expect(getStatus()).toBe("signed-in");
});

test("a definite 401 still signs out, even with a remembered user", async () => {
  localStorage.setItem("ymer.user", JSON.stringify(user));
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
  expect(await loadSession()).toBeNull();
  expect(getStatus()).toBe("signed-out");
  expect(rememberedUser()).toBeNull();
});

test("the connection banner explains offline editing and missing copies", () => {
  expect(collabNotice({ status: "connected", localCopy: true }, true)).toBe("");
  expect(collabNotice({ status: "connecting", localCopy: null }, true)).toBe("Connecting…");
  expect(collabNotice({ status: "connecting", localCopy: true }, false)).toMatch(/saved on this device/);
  expect(collabNotice({ status: "disconnected", localCopy: false }, false)).toMatch(/hasn't been opened on this device/);
  expect(collabNotice({ status: "denied", localCopy: true }, false)).toMatch(/no longer have access/);
});

test.each(["error", "blocked", "throw"] as const)("database deletion %s rejects cleanup and preserves offline-edit metadata", async (outcome) => {
  markPending("private-user", "draft");
  const before = localStorage.getItem("ymer.offline.private-user");
  vi.stubGlobal("indexedDB", {
    databases: async () => [{ name: "ymer-doc:private-user:orphan" }],
    deleteDatabase: () => {
      if (outcome === "throw") throw new Error("Storage unavailable");
      const request = {} as { onerror?: () => void; onblocked?: () => void };
      queueMicrotask(() => outcome === "error" ? request.onerror?.() : request.onblocked?.());
      return request;
    },
  });
  await expect(wipeOfflineData()).rejects.toThrow(outcome === "blocked" ? "Close other Ymer tabs" : "Could not delete offline data");
  expect(pendingPages("private-user")).toEqual(["draft"]);
  expect(isKnown("private-user", "draft")).toBe(true);
  expect(localStorage.getItem("ymer.offline.private-user")).toBe(before);
});

test("cleanup fails closed when database enumeration is unavailable", async () => {
  markPending("private-user", "draft");
  const deleteDatabase = vi.fn();
  vi.stubGlobal("indexedDB", { deleteDatabase });
  await expect(wipeOfflineData()).rejects.toThrow("Update your browser or Android System WebView");
  expect(deleteDatabase).not.toHaveBeenCalled();
  expect(pendingPages("private-user")).toEqual(["draft"]);
});

test("database enumeration rejection is not reported as a successful wipe", async () => {
  markPending("private-user", "draft");
  vi.stubGlobal("indexedDB", { databases: async () => { throw new Error("Storage denied"); } });
  await expect(wipeOfflineData()).rejects.toThrow("Could not clear this device's offline data");
  expect(pendingPages("private-user")).toEqual(["draft"]);
});

test.each(["reject", "retained"] as const)("cache deletion %s preserves recovery lists and rejects cleanup", async (outcome) => {
  markPending("private-user", "draft");
  vi.stubGlobal("caches", {
    delete: async () => {
      if (outcome === "reject") throw new Error("Cache unavailable");
      return false;
    },
    has: async () => true,
  });
  await expect(wipeOfflineData()).rejects.toThrow(outcome === "reject" ? "Could not clear this device's offline data" : "Could not clear cached data");
  expect(pendingPages("private-user")).toEqual(["draft"]);
  expect(localStorage.getItem("ymer.offline.private-user")).not.toBeNull();
});

test("orphaned databases are deleted without deleting the retained user's copies", async () => {
  const deleted: string[] = [];
  vi.stubGlobal("indexedDB", {
    databases: async () => [{ name: "ymer-doc:old-user:orphan" }, { name: "ymer-doc:current-user:kept" }, { name: "other-app" }],
    deleteDatabase: (name: string) => {
      deleted.push(name);
      const request = {} as { onsuccess?: () => void };
      queueMicrotask(() => request.onsuccess?.());
      return request;
    },
  });
  await wipeOfflineData({ keepUser: "current-user" });
  expect(deleted).toEqual(["ymer-doc:old-user:orphan"]);
});

test("sign-in clears the unscoped API cache even when no other user's page copies are known", async () => {
  const cacheDelete = vi.fn(async () => false);
  vi.stubGlobal("caches", { delete: cacheDelete, has: async () => false });
  await wipeOfflineData({ keepUser: "current-user" });
  expect(cacheDelete).toHaveBeenCalledWith("ymer-api");
});

test("failed localStorage removal rejects cleanup instead of claiming all device data was removed", async () => {
  markPending("private-user", "draft");
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("Storage denied"); });
  await expect(wipeOfflineData()).rejects.toThrow("Could not clear this device's offline data");
  expect(pendingPages("private-user")).toEqual(["draft"]);
});
