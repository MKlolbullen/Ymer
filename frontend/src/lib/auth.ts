import { useSyncExternalStore } from "react";

import { OfflineCleanupError, wipeOfflineData } from "@/offline/store";

import { api, loadSession } from "./api";
// Register cache isolation for login/logout and API-driven session changes alike.
import "./queryClient";
import {
  getSession,
  getStatus,
  onOtherTabChange,
  setCsrfToken,
  setSession,
  subscribe,
  type Session,
  type SessionStatus,
} from "./session";
import type { User } from "./types";

type AuthResponse = { user: User; csrf_token: string };

const cleanupListeners = new Set<() => void>();
let cleanupError: string | null = null;
let cleanupOptions: { keepUser?: string } = {};

async function cleanOfflineData(options: { keepUser?: string } = {}): Promise<void> {
  cleanupOptions = options;
  try {
    await wipeOfflineData(options);
    cleanupError = null;
  } catch (error) {
    cleanupError = error instanceof OfflineCleanupError ? error.message
      : "Could not clear this device's offline data. Clear this site's data in settings before sharing this device.";
    throw error;
  } finally {
    cleanupListeners.forEach((listener) => listener());
  }
}

export function useOfflineCleanupError(): string | null {
  return useSyncExternalStore((listener) => {
    cleanupListeners.add(listener);
    return () => cleanupListeners.delete(listener);
  }, () => cleanupError);
}

export function retryOfflineCleanup(): Promise<void> {
  return cleanOfflineData(cleanupOptions);
}

async function store(response: AuthResponse): Promise<Session> {
  try {
    await cleanOfflineData({ keepUser: response.user.id });
  } catch (error) {
    // The server has already changed cookies. Do not keep displaying the prior user.
    setSession(null);
    throw error;
  }
  setCsrfToken(response.csrf_token);
  const session = { user: response.user };
  setSession(session);
  return session;
}

export function useSession(): Session | null {
  return useSyncExternalStore(subscribe, getSession);
}

export function useSessionStatus(): SessionStatus {
  return useSyncExternalStore(subscribe, getStatus);
}

let started = false;

/** Find out who is signed in (once per page load), and follow other tabs from then on. */
export function startSession(): void {
  if (started) return;
  started = true;
  void loadSession();
  onOtherTabChange(() => void loadSession());
}

export async function login(email: string, password: string): Promise<Session> {
  return store(await api<AuthResponse>("/auth/login", { method: "POST", json: { email, password } }));
}

export async function register(
  email: string,
  password: string,
  displayName: string,
): Promise<Session> {
  return store(
    await api<AuthResponse>("/auth/register", {
      method: "POST",
      json: { email, password, display_name: displayName },
    }),
  );
}

/** Sign out and delete this device's offline copies (edits not yet synced are lost). */
export async function logout(): Promise<void> {
  // Cookies are httpOnly: a failed request cannot be treated as a local sign-out.
  await api("/auth/logout", { method: "POST" });
  setSession(null);
  await cleanOfflineData();
}
