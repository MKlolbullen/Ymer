import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Page } from "@/lib/types";

import type { Factory, FactoryRelease, MergePlan } from "./api";
import { HandoffChecklist, Push } from "./Portability";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

afterEach(() => {
  cleanup();
  api.mockReset();
});

const page = { id: "page", workspace_id: "ws", title: "Shop" } as Page;
const factory = {
  can_edit: true,
  delivery: { git_remote: "https://github.com/t/shop.git", git_branch: "main", git_hosts: ["github.com"] },
} as unknown as Factory;
const release = { id: "r3", number: 3, pushes: [] } as unknown as FactoryRelease;

function wrap(ui: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const plan: MergePlan = {
  base_release: 2,
  head_sha: "a".repeat(40),
  kept: ["NOTES.md"],
  added: ["src/new.ts"],
  changed: [],
  removed: [],
  merged: ["src/app.ts"],
  conflicts: [{ path: "src/cart.ts", kind: "edited", base: "a", repo: "human", ymer: "ymer" }],
  resolved: {},
  migrations: ["migrations/0003.sql"],
  adapted_from: null,
  blocked: true,
};

describe("Push", () => {
  it("checks the branch first and pushes only once every conflict has a side", async () => {
    api.mockImplementation((path: string) =>
      Promise.resolve(
        path.endsWith("/push/plan") ? { plan: { ...plan, release: 3 } } : { push: { status: "pushed", branch: "main", commit_sha: "b".repeat(40) } },
      ),
    );
    wrap(<Push page={page} factory={factory} release={release} />);
    fireEvent.click(screen.getByRole("button", { name: "Check the branch" }));
    await screen.findByText(/Merging against release 2/);
    expect(screen.getByText(/New database migrations/)).toBeTruthy();
    expect(screen.getByText("human")).toBeTruthy();
    const pushButton = screen.getByRole("button", { name: "Push release 3" }) as HTMLButtonElement;
    expect(pushButton.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("Keep the repository's"));
    expect(pushButton.disabled).toBe(false);
    fireEvent.click(pushButton);
    await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    const [path, options] = api.mock.calls[1] as [string, { json: Record<string, unknown> }];
    expect(path).toBe("/workspaces/ws/factories/page/releases/3/push");
    expect(options.json).toMatchObject({
      resolutions: { "src/cart.ts": "repo" },
      expected_head: "a".repeat(40),
      branch: "main",
    });
  });
});

describe("HandoffChecklist", () => {
  it("lists what the customer gets", async () => {
    api.mockResolvedValue({
      ready: false,
      manifest: null,
      artifact: { stored: true, digest: "sha256:" + "c".repeat(64), size: 10 },
      checklist: [
        { key: "manifest", label: "Product manifest", ok: true, detail: ".ymer/product.yaml" },
        { key: "credentials", label: "No credentials in the files", ok: false, detail: ".env (a file that holds secrets)" },
      ],
    });
    wrap(<HandoffChecklist page={page} release={release} />);
    await screen.findByText("Handoff needs attention");
    expect(screen.getByText(/\.env \(a file that holds secrets\)/)).toBeTruthy();
  });
});
