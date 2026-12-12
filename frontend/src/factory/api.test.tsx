import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Factory, SideEffect } from "./api";
import { useFactory, useFactoryMutations } from "./api";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("factory unresolved changes", () => {
  it("refreshes the factory query after an unresolved change is resolved", async () => {
    const change: SideEffect = {
      id: "effect",
      run_id: "run",
      task_key: 2,
      connector: "github",
      tool: "create_issue",
      status: "pending",
      created_at: "2026-12-11T12:00:00Z",
      finished_at: null,
    };
    let factoryReads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "POST") {
          return new Response(JSON.stringify({ side_effect: { ...change, status: "confirmed" } }), {
            headers: { "Content-Type": "application/json" },
          });
        }
        factoryReads += 1;
        const factory = {
          page_id: "page",
          checks: null,
          build: {
            latest_run: null,
            unresolved_changes: factoryReads === 1 ? [change] : [],
            file_count: 0,
            sandbox: "fake",
          },
        } as unknown as Factory;
        return new Response(JSON.stringify({ factory }), {
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(
      () => ({
        factory: useFactory("workspace", "page"),
        mutations: useFactoryMutations("workspace", "page"),
      }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.factory.data?.build.unresolved_changes).toEqual([change]));
    await act(async () => {
      await result.current.mutations.resolveSideEffect.mutateAsync({ id: change.id, made: true });
    });
    await waitFor(() => expect(result.current.factory.data?.build.unresolved_changes).toEqual([]));
    expect(factoryReads).toBe(2);
    client.clear();
  });
});
