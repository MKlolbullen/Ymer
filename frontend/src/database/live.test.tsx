import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";

import { useWorkspaceDatabaseEvents } from "./live";

type Config = { onAuthenticated?: () => void; onStatus?: (data: { status: string }) => void };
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
vi.mock("@/lib/api", () => ({ collabToken: async () => "token" }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  providers.length = 0;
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
