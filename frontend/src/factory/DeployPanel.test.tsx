import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Page } from "@/lib/types";

import type { DeployState, Deployment, Factory, FactoryRelease } from "./api";
import { DeployPanel } from "./DeployPanel";

const api = vi.hoisted(() => vi.fn());
// errorText tells an ApiError (shown as it is) from anything else (a fallback text).
vi.mock("@/lib/api", () => ({
  api,
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public errors?: unknown,
      public reason?: string,
    ) {
      super(message);
    }
  },
}));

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
  reconciliation_required: false,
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

  it("blocks deploy and requires explicit confirmation to reconcile SSH state", async () => {
    const target = {
      kind: "ssh" as const,
      auto_on_accept: false,
      problem: "Remote state is uncertain.",
      host: "203.0.113.7",
      user: "deploy",
      port: 22,
      public_port: 8080,
      url: "http://203.0.113.7:8080",
    };
    api.mockResolvedValue(state({ target }));
    show(state({
      target,
      reconciliation_required: true,
      live: deployment({ kind: "ssh" }),
    }));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: /Deploy release 2 again/ }).disabled).toBe(true);
    expect(screen.queryByText(/Release 2 is live/)).toBeNull();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      fireEvent.click(screen.getByRole("button", { name: "Reconcile and take down" }));
      expect(api).not.toHaveBeenCalled();
      confirm.mockReturnValue(true);
      fireEvent.click(screen.getByRole("button", { name: "Reconcile and take down" }));
      await waitFor(() => expect(api).toHaveBeenCalledWith(
        "/workspaces/ws/factories/page/deploy?confirm_reconcile=true",
        { method: "DELETE" },
      ));
    } finally {
      confirm.mockRestore();
    }
  });

  it("offers a new login key for the same server while reconciliation is pending", async () => {
    const target = {
      kind: "ssh" as const,
      auto_on_accept: true,
      problem: "Remote state is uncertain.",
      host: "203.0.113.7",
      user: "deploy",
      port: 2222,
      public_port: 8080,
      public_url: "https://shop.example.com",
      url: "https://shop.example.com",
      host_key: "ssh-ed25519 AAAAhost",
      has_key: true,
      public_key: "ssh-ed25519 AAAAold ymer-deploy-1",
    };
    // Not offered while nothing is wrong: the key is then changed with the form.
    show(state({ target: { ...target, problem: null } }));
    expect(screen.queryByRole("button", { name: "Make a new login key" })).toBeNull();
    cleanup();

    show(state({ target, reconciliation_required: true }));
    // The form that could move the app stays away; only the repair is offered.
    expect(screen.queryByRole("button", { name: "Change" })).toBeNull();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      fireEvent.click(screen.getByRole("button", { name: "Make a new login key" }));
      expect(api).not.toHaveBeenCalled();
      expect(confirm.mock.calls.at(-1)?.[0]).toContain("authorized_keys");
      confirm.mockReturnValue(true);
      api.mockResolvedValue(
        state({
          target: { ...target, public_key: "ssh-ed25519 AAAAnew ymer-deploy-2" },
          reconciliation_required: true,
        }),
      );
      fireEvent.click(screen.getByRole("button", { name: "Make a new login key" }));
      // Everything but the key is sent as it is stored: the app does not move.
      await waitFor(() =>
        expect(api).toHaveBeenCalledWith("/workspaces/ws/factories/page/deploy/target", {
          method: "PUT",
          json: {
            kind: "ssh",
            host: "203.0.113.7",
            port: 2222,
            user: "deploy",
            public_port: 8080,
            public_url: "https://shop.example.com",
            auto_on_accept: true,
            new_key: true,
          },
        }),
      );
      await screen.findByText("ssh-ed25519 AAAAnew ymer-deploy-2");
      expect(screen.getByRole("button", { name: "Reconcile and take down" })).toBeTruthy();
    } finally {
      confirm.mockRestore();
    }
  });

  it("lets an owner stop tracking an app whose server is gone, once asking it failed", async () => {
    const target = {
      kind: "ssh" as const,
      auto_on_accept: false,
      problem: "Remote state is uncertain.",
      host: "203.0.113.7",
      user: "deploy",
      port: 22,
      public_port: 8080,
      url: "http://203.0.113.7:8080",
    };
    const uncertain = state({ target, reconciliation_required: true });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    try {
      // An editor who is not the owner is not offered it.
      api.mockRejectedValue(new Error("Could not connect to the server"));
      show(uncertain);
      fireEvent.click(screen.getByRole("button", { name: "Reconcile and take down" }));
      await screen.findByText("The app could not be taken down.");
      expect(screen.queryByRole("button", { name: "Stop tracking the app there" })).toBeNull();
      cleanup();
      api.mockClear();

      const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: Infinity } },
      });
      qc.setQueryData(["factory-deploy", "ws", "page"], uncertain);
      render(
        <QueryClientProvider client={qc}>
          <DeployPanel
            page={{ ...page, my_role: "owner" } as Page}
            factory={factory}
            release={release}
          />
        </QueryClientProvider>,
      );
      // Nothing is offered before the server was asked.
      expect(screen.queryByRole("button", { name: "Stop tracking the app there" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Reconcile and take down" }));
      const giveUp = await screen.findByRole("button", { name: "Stop tracking the app there" });
      api.mockResolvedValue(state({ target: { ...target, problem: null } }));
      fireEvent.click(giveUp);
      await waitFor(() => expect(api).toHaveBeenCalledWith(
        "/workspaces/ws/factories/page/deploy?confirm_reconcile=true&abandon_remote=true",
        { method: "DELETE" },
      ));
      expect(confirm.mock.calls.at(-1)?.[0]).toContain("203.0.113.7");
      await waitFor(() =>
        expect(screen.queryByRole("button", { name: "Stop tracking the app there" })).toBeNull(),
      );
    } finally {
      confirm.mockRestore();
    }
  });

  describe("stop tracking the app when the stored target is no longer its server", () => {
    // The uncertain deployment is an SSH one, but the target is gone or not SSH (only a
    // hand repair of the database gets here). Reconciling is refused in that state, so
    // giving the server up is the owner's only way out, and the panel offers it.
    const uncertain = deployment({
      kind: "ssh",
      status: "failed",
      url: "http://203.0.113.7:8080",
      stop_reason: "reconcile required",
    });
    const hosted = {
      kind: "hosted" as const,
      auto_on_accept: false,
      problem: "Remote state is uncertain. Reconcile the SSH deployment first.",
      url: "https://shop-abc123.example.app",
      name: "shop-abc123",
    };
    const giveUp = () => screen.queryByRole("button", { name: "Stop tracking the app there" });

    function asOwner(shown: DeployState, role = "owner") {
      const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: Infinity } },
      });
      qc.setQueryData(["factory-deploy", "ws", "page"], shown);
      render(
        <QueryClientProvider client={qc}>
          <DeployPanel
            page={{ ...page, my_role: role } as Page}
            factory={factory}
            release={release}
          />
        </QueryClientProvider>,
      );
    }

    it.each([
      ["gone", null],
      ["no longer SSH", hosted],
    ])("is offered to the owner when the target is %s", async (_, target) => {
      const shown = state({ target, reconciliation_required: true, history: [uncertain] });
      const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
      try {
        api.mockResolvedValue(state({ target, history: [] }));
        asOwner(shown);
        const button = giveUp();
        expect(button).not.toBeNull();
        fireEvent.click(button!);
        await waitFor(() =>
          expect(api).toHaveBeenCalledWith(
            "/workspaces/ws/factories/page/deploy?confirm_reconcile=true&abandon_remote=true",
            { method: "DELETE" },
          ),
        );
        expect(confirm.mock.calls.at(-1)?.[0]).toContain("Stop tracking the app");
      } finally {
        confirm.mockRestore();
      }
    });

    it("is not offered to an editor, or while a deploy is running", () => {
      asOwner(state({ target: null, reconciliation_required: true, history: [uncertain] }), "editor");
      expect(giveUp()).toBeNull();
      cleanup();
      asOwner(
        state({
          target: null,
          reconciliation_required: true,
          history: [uncertain],
          deploying: deployment({ id: "d2", kind: "ssh", status: "deploying", url: null }),
        }),
      );
      expect(giveUp()).toBeNull();
    });
  });

  describe("stop tracking the app, around a running deploy", () => {
    const target = {
      kind: "ssh" as const,
      auto_on_accept: false,
      problem: null,
      host: "203.0.113.7",
      user: "deploy",
      port: 22,
      public_port: 8080,
      url: "http://203.0.113.7:8080",
    };
    const live = deployment({ kind: "ssh", url: target.url });
    const idle = state({ target, live });
    const busy = state({
      target,
      live,
      deploying: deployment({ id: "d2", kind: "ssh", status: "deploying", url: null }),
    });
    const key = ["factory-deploy", "ws", "page"];
    const offer = () => screen.queryByRole("button", { name: "Stop tracking the app there" });
    // What the server answers to a take-down while a worker holds a deploy.
    const refusal = () =>
      new ApiError(409, "A deploy is running. Take the app down later.", undefined, "deploy_running");

    /** The owner's panel, on a page that shows `shown`; `answer` is what the API says. */
    function owner(shown: DeployState, answer: (method?: string) => Promise<DeployState>) {
      api.mockImplementation((_path: string, init?: { method?: string }) => answer(init?.method));
      const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: Infinity } },
      });
      qc.setQueryData(key, shown);
      render(
        <QueryClientProvider client={qc}>
          <DeployPanel
            page={{ ...page, my_role: "owner" } as Page}
            factory={factory}
            release={release}
          />
        </QueryClientProvider>,
      );
      return qc;
    }

    /** Whether the offer was on the page at any moment from now on. */
    function watchOffer() {
      const seen: boolean[] = [];
      const watch = new MutationObserver(() => seen.push(!!offer()));
      watch.observe(document.body, { childList: true, subtree: true, characterData: true });
      return { seen, stop: () => watch.disconnect() };
    }

    it("is not offered after a take-down refused because a deploy is running", async () => {
      // The page is behind: someone else started a deploy, and the take-down is refused
      // for that. Nothing has said the server is gone.
      let now = busy;
      let fails: Error = refusal();
      const qc = owner(idle, (method) =>
        method === "DELETE" ? Promise.reject(fails) : Promise.resolve(now),
      );
      const offered = watchOffer();
      fireEvent.click(screen.getByRole("button", { name: "Take the app down" }));
      await screen.findByText("A deploy is running. Take the app down later.");
      // The state is read again, so the page catches up.
      expect(api).toHaveBeenCalledWith("/workspaces/ws/factories/page/deploy");
      await screen.findByText(/Deploying release 2/);

      // The deploy ends. It is still the same refusal, so it is still not offered.
      now = idle;
      await qc.invalidateQueries({ queryKey: key });
      await waitFor(() => expect(screen.queryByText(/Deploying release 2/)).toBeNull());
      offered.stop();
      expect(offered.seen.length).toBeGreaterThan(0);
      expect(offered.seen).not.toContain(true); // not even for a moment

      // A take-down that fails for another reason may be the server not answering.
      fails = new ApiError(409, "Could not take the app down: no answer.");
      fireEvent.click(screen.getByRole("button", { name: "Take the app down" }));
      await screen.findByRole("button", { name: "Stop tracking the app there" });
    });

    it("is not offered when that deploy ended before the page read the state again", async () => {
      // The refusal decides, not what the page reads afterwards: by then the deploy can
      // be over, and the app it put live is not one to stop tracking.
      const qc = owner(idle, (method) =>
        method === "DELETE" ? Promise.reject(refusal()) : Promise.resolve(idle),
      );
      const offered = watchOffer();
      fireEvent.click(screen.getByRole("button", { name: "Take the app down" }));
      await screen.findByText("A deploy is running. Take the app down later.");
      await waitFor(() =>
        expect(api).toHaveBeenCalledWith("/workspaces/ws/factories/page/deploy"),
      );
      await waitFor(() => expect(qc.isFetching()).toBe(0));
      offered.stop();
      expect(offered.seen.length).toBeGreaterThan(0);
      expect(offered.seen).not.toContain(true);
      expect(screen.queryByText(/Deploying release 2/)).toBeNull();
    });

    it("comes back after someone's deploy, for a take-down the server did not answer", async () => {
      let now = idle;
      const qc = owner(idle, (method) =>
        method === "DELETE"
          ? Promise.reject(new ApiError(409, "Could not take the app down: no answer."))
          : Promise.resolve(now),
      );
      fireEvent.click(screen.getByRole("button", { name: "Take the app down" }));
      await screen.findByRole("button", { name: "Stop tracking the app there" });
      // While a worker holds a deploy the server would refuse to be given up.
      now = busy;
      await qc.invalidateQueries({ queryKey: key });
      await screen.findByText(/Deploying release 2/);
      expect(offer()).toBeNull();
      // Afterwards the take-down is as unanswered as it was.
      now = idle;
      await qc.invalidateQueries({ queryKey: key });
      await screen.findByRole("button", { name: "Stop tracking the app there" });
      expect(screen.getByText("Could not take the app down: no answer.")).toBeTruthy();
    });

    it("shows a failed take-down without waiting for the state to be read again", async () => {
      // The API cannot be reached: the take-down fails and the state stays unread.
      owner(idle, (method) =>
        method === "DELETE" ? Promise.reject(new Error("offline")) : new Promise(() => {}),
      );
      fireEvent.click(screen.getByRole("button", { name: "Take the app down" }));
      await screen.findByText("The app could not be taken down.");
      expect(api).toHaveBeenCalledWith("/workspaces/ws/factories/page/deploy");
      expect(screen.getByRole("button", { name: "Take the app down" })).toBeTruthy();
      expect(offer()).not.toBeNull();
    });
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
