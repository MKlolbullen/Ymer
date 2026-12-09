import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Page } from "@/lib/types";

import type { DeployState, Deployment, Factory, FactoryRelease } from "./api";
import { DeployPanel } from "./DeployPanel";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

afterEach(() => {
  cleanup();
  api.mockReset();
});

const page = { id: "page", workspace_id: "ws", title: "Shop" } as Page;
const factory = { can_edit: true } as Factory;
const release = { number: 2, deployable: true } as FactoryRelease;

const deployment = (extra: Partial<Deployment>): Deployment => ({
  id: "d1",
  release_number: 2,
  kind: "hosted",
  status: "live",
  url: "https://shop.example.app",
  static: false,
  simulated: false,
  error: null,
  log: null,
  by_customer: false,
  created_at: new Date().toISOString(),
  live_at: new Date().toISOString(),
  stopped_at: null,
  stop_reason: null,
  ...extra,
});

const state = (extra: Partial<DeployState>): DeployState => ({
  target: null,
  live: null,
  deploying: null,
  history: [],
  hosted: {
    available: true,
    suffix: ".example.app",
    scheme: "https",
    suggested_name: "shop-abc123",
  },
  ...extra,
});

function show(data: DeployState) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  qc.setQueryData(["factory-deploy", "ws", "page"], data);
  render(
    <QueryClientProvider client={qc}>
      <DeployPanel page={page} factory={factory} release={release} />
    </QueryClientProvider>,
  );
  return qc;
}

describe("deploy panel", () => {
  it("asks where the app runs first, with a suggested address", async () => {
    api.mockResolvedValue(state({}));
    show(state({}));
    expect(screen.getByLabelText<HTMLInputElement>("App name").value).toBe(
      "shop-abc123",
    );
    api.mockResolvedValue(
      state({
        target: {
          kind: "hosted",
          auto_on_accept: false,
          problem: null,
          url: "https://shop-abc123.example.app",
          name: "shop-abc123",
        },
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/workspaces/ws/factories/page/deploy/target",
        {
          method: "PUT",
          json: { kind: "hosted", name: "shop-abc123", auto_on_accept: false },
        },
      ),
    );
    await screen.findByRole("button", { name: "Deploy release 2" });
  });

  it("shows where it is live and deploys with one button", async () => {
    const target = {
      kind: "hosted" as const,
      auto_on_accept: true,
      problem: null,
      url: "https://shop.example.app",
      name: "shop",
    };
    api.mockResolvedValue(
      state({ target, live: deployment({ release_number: 1 }) }),
    );
    show(
      state({
        target,
        live: deployment({ release_number: 1 }),
        history: [deployment({ release_number: 1 })],
      }),
    );
    expect(
      screen
        .getByRole("link", { name: /shop\.example\.app/ })
        .getAttribute("href"),
    ).toBe("https://shop.example.app");
    expect(
      screen.getByText(/Deploys by itself when the customer accepts/),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Deploy release 2" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/workspaces/ws/factories/page/releases/2/deploy",
        { method: "POST" },
      ),
    );
    expect(
      screen.getByRole("button", { name: "Take the app down" }),
    ).toBeTruthy();
  });

  it("shows the key to add on an SSH server, and why a deploy failed", () => {
    const target = {
      kind: "ssh" as const,
      auto_on_accept: false,
      problem: null,
      url: "http://203.0.113.7:8080",
      host: "203.0.113.7",
      port: 22,
      user: "deploy",
      public_port: 8080,
      public_url: null,
      host_key: null,
      has_key: true,
      public_key: "ssh-ed25519 AAAAkey ymer-deploy-1",
    };
    const failed = deployment({
      kind: "ssh",
      status: "failed",
      error: "The image did not build.",
      log: "npm ERR!",
    });
    show(state({ target, history: [failed] }));
    expect(screen.getByText("ssh-ed25519 AAAAkey ymer-deploy-1")).toBeTruthy();
    expect(screen.getByText("The image did not build.")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Check the connection" }),
    ).toBeTruthy();
  });

  it("is not shown for apps that are not deployed", () => {
    const qc = new QueryClient();
    qc.setQueryData(["factory-deploy", "ws", "page"], state({}));
    const { container } = render(
      <QueryClientProvider client={qc}>
        <DeployPanel
          page={page}
          factory={factory}
          release={{ number: 1, deployable: false } as FactoryRelease}
        />
      </QueryClientProvider>,
    );
    expect(container.textContent).toBe("");
  });
});
