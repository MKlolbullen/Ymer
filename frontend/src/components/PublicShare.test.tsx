import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Page } from "@/lib/types";
import { PublicShare } from "./PublicShare";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));
vi.mock("@/offline/connectivity", () => ({ useOnline: () => true }));
vi.mock("@/lib/app", () => ({ IN_APP: false }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); api.mockReset(); });

test.each(["POST", "DELETE"] as const)("a stale status request cannot overwrite %s", async (method) => {
  const old = { share: { token: "old", title: "title", content: "old" } };
  const updated = { share: method === "POST" ? { token: "new", title: "title", content: "new" } : null };
  let resolveStatus!: (value: typeof old) => void;
  api.mockImplementation((_path: string, options?: { method?: string }) =>
    options?.method ? Promise.resolve(updated) : new Promise((resolve) => { resolveStatus = resolve; }));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const key = ["public-share", "workspace", "page"];
  qc.setQueryData(key, old);
  render(<QueryClientProvider client={qc}><PublicShare page={{ id: "page", workspace_id: "workspace" } as Page} /></QueryClientProvider>);
  await waitFor(() => expect(resolveStatus).toBeDefined());
  fireEvent.click(screen.getByRole("button", { name: method === "POST" ? "Republish" : "Revoke link" }));
  await waitFor(() => expect(qc.getQueryData(key)).toEqual(updated));
  await act(async () => { resolveStatus(old); });
  expect(qc.getQueryData(key)).toEqual(updated);
  if (method === "POST") expect(screen.getByLabelText<HTMLInputElement>("Public link").value).toContain("/public/new");
  else expect(screen.queryByLabelText("Public link")).toBeNull();
  qc.clear();
});
