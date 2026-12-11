import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";

import { useWorkspaceDatabaseEvents } from "./live";

type Config = {
  token: () => Promise<string>;
  onAuthenticated?: () => void;
  onAuthenticationFailed?: (data: { reason: string }) => void;
  onStatus?: (data: { status: string }) => void;
};
const providers = vi.hoisted(() => [] as { config: Config; disconnect: () => void; connect: () => void }[]);

vi.mock("@hocuspocus/provider", () => ({
  HocuspocusProvider: class {
    config: Config;
    disconnect = vi.fn();
    connect = vi.fn();
    destroy = vi.fn();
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
