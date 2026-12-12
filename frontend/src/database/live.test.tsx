import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi, type Mock } from "vitest";

import { useWorkspaceDatabaseEvents } from "./live";

type Config = {
  token: () => Promise<string>;
  onAuthenticated?: () => void;
  onAuthenticationFailed?: (data: { reason: string }) => void;
  onStatus?: (data: { status: string }) => void;
};
type FakeProvider = {
  config: Config;
  disconnect: () => void;
  connect: () => void;
  sendToken: Mock<() => Promise<void>>;
  startSync: Mock<() => void>;
};
const providers = vi.hoisted(() => [] as FakeProvider[]);

vi.mock("@hocuspocus/provider", () => ({
  HocuspocusProvider: class {
    config: Config;
    disconnect = vi.fn();
    connect = vi.fn();
    destroy = vi.fn();
    /** Like the real one: fetch a token, and report a failed fetch as a failed authentication. */
    sendToken = vi.fn(async () => {
      try {
        await this.config.token();
      } catch (error) {
        this.config.onAuthenticationFailed?.({ reason: `Failed to get token during sendToken(): ${error}` });
      }
    });
    startSync = vi.fn();
    constructor(config: Config) {
      this.config = config;
      providers.push(this);
    }
  },
}));
const collabToken = vi.hoisted(() => vi.fn(async () => "token"));
vi.mock("@/lib/api", () => ({ collabToken }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  providers.length = 0;
  collabToken.mockReset();
  collabToken.mockResolvedValue("token");
});

function open() {
  const qc = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const hook = renderHook(() => useWorkspaceDatabaseEvents("w1", "u1", true, true), { wrapper });
  return { hook, provider: providers[0]!, qc };
}

/** What the real provider does when the server asks for a fresh token and the fetch fails. */
async function failTokenRequest(config: Config) {
  await config.token().catch((error) => config.onAuthenticationFailed?.({ reason: `Failed to get token during sendToken(): ${error}` }));
}

test("a fresh token that could not be fetched does not end live updates", async () => {
  const { hook, provider, qc } = open();
  act(() => provider.config.onAuthenticated?.());
  expect(hook.result.current).toBe(true);

  // The collab service asks an open connection for a fresh token now and then. Failing
  // to fetch one leaves the connection as it is; the service closes it if it must.
  collabToken.mockRejectedValueOnce(new Error("502"));
  await act(() => failTokenRequest(provider.config));
  expect(hook.result.current).toBe(true);
  qc.clear();
});

test("a refusal ends live updates", async () => {
  const { hook, provider, qc } = open();
  act(() => provider.config.onAuthenticated?.());
  await act(async () => {
    await provider.config.token();
    provider.config.onAuthenticationFailed?.({ reason: "permission-denied" });
  });
  expect(hook.result.current).toBe(false);
  qc.clear();
});

test("the workspace events connection is left open instead of being cut every minute", async () => {
  vi.useFakeTimers();
  const qc = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const hook = renderHook(() => useWorkspaceDatabaseEvents("w1", "u1", true, true), { wrapper });
  const provider = providers[0]!;
  act(() => provider.config.onAuthenticated?.());
  expect(hook.result.current).toBe(true);

  // disconnect() makes the provider stay disconnected (a connect() right after it does
  // nothing while the old socket is still closing), which used to end live updates after
  // a minute. The collab service re-checks access on open connections itself.
  await act(() => vi.advanceTimersByTimeAsync(5 * 60_000));
  expect(provider.disconnect).not.toHaveBeenCalled();
  expect(hook.result.current).toBe(true);
  qc.clear();
});

test("a first token that could not be fetched is asked for again on the same connection", async () => {
  vi.useFakeTimers();
  collabToken.mockRejectedValue(new TypeError("Failed to fetch"));
  const { hook, provider, qc } = open();
  act(() => provider.config.onStatus?.({ status: "connected" }));
  await act(() => provider.sendToken()); // what the provider does when its socket opens
  expect(hook.result.current).toBe(false);

  // The socket stays open, so nothing else would ever send a token on it: database
  // views would fall back to polling for as long as the workspace stays open.
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);
  collabToken.mockResolvedValue("token");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(provider.sendToken).toHaveBeenCalledTimes(3);
  expect(provider.startSync).toHaveBeenCalledTimes(1);
  act(() => provider.config.onAuthenticated?.());
  expect(hook.result.current).toBe(true);

  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(provider.sendToken).toHaveBeenCalledTimes(3);
  qc.clear();
});

test("a permission check that could not be made is retried; a refusal is not", async () => {
  vi.useFakeTimers();
  const { hook, provider, qc } = open();
  act(() => provider.config.onStatus?.({ status: "connected" }));
  await act(async () => {
    await provider.config.token();
    provider.config.onAuthenticationFailed?.({ reason: "backend-unavailable" });
  });
  expect(hook.result.current).toBe(false);
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(1);
  expect(provider.startSync).toHaveBeenCalledTimes(1);

  act(() => provider.config.onAuthenticationFailed?.({ reason: "permission-denied" }));
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(provider.sendToken).toHaveBeenCalledTimes(1);
  expect(hook.result.current).toBe(false);
  qc.clear();
});

test("a token request that could not be answered is answered a little later", async () => {
  vi.useFakeTimers();
  const { hook, provider, qc } = open();
  act(() => provider.config.onStatus?.({ status: "connected" }));
  act(() => provider.config.onAuthenticated?.());

  collabToken.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await act(() => provider.sendToken()); // the server asked; the API is down for a moment
  expect(hook.result.current).toBe(true);
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(provider.sendToken).toHaveBeenCalledTimes(2);
  // The connection was never lost, so there is nothing to start over.
  expect(provider.startSync).not.toHaveBeenCalled();
  expect(hook.result.current).toBe(true);
  qc.clear();
});
