import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { McpAccessPage, setupText, type McpRequest, type McpToken } from "./McpAccessPage";

vi.mock("@/lib/api", () => ({ api: vi.fn(), apiOrigin: (path: string) => path }));

afterEach(cleanup);

const token: McpToken = {
  id: "t1", name: "Laptop", prefix: "ymr_abcdef", scope: "read", factory_ids: null,
  created_at: "2026-12-11T10:00:00Z", expires_at: "2099-01-10T10:00:00Z", last_used_at: null,
  revoked_at: null, active: true, mine: true,
};

/** Answers the requests list with ``requests`` and everything else from ``answers``,
 * in order, so the two queries on the page do not race for the same answers. */
function serve(answers: unknown[], requests: McpRequest[][] = [[]]) {
  vi.mocked(api).mockReset();
  vi.mocked(api).mockImplementation(async (path: string) => {
    if (path.includes("/mcp-requests?")) return { requests: requests.length > 1 ? requests.shift() : requests[0] };
    return answers.shift();
  });
}

function page() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/w/ws1/ai-tools"]}>
        <Routes><Route path="/w/:workspaceId/ai-tools" element={<McpAccessPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("shows a new token once and lists tokens without their secret", async () => {
  serve([
    { enabled: true, max_days: 30, tokens: [] },
    { token, secret: "ymr_secret-value" },
    { enabled: true, max_days: 30, tokens: [token] },
  ]);
  page();
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Laptop" } });
  fireEvent.click(screen.getByText("Make token"));
  expect((await screen.findByLabelText("New token")).textContent).toBe("ymr_secret-value");
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-tokens", { method: "POST", json: { name: "Laptop" } });
  await screen.findByText("Revoke");
  expect(screen.getByText("ymr_abcdef…")).toBeTruthy();
});

it("revokes a token", async () => {
  serve([
    { enabled: true, max_days: 30, tokens: [token] },
    { token: { ...token, active: false } },
    { enabled: true, max_days: 30, tokens: [{ ...token, active: false, revoked_at: "2026-12-11T11:00:00Z" }] },
  ]);
  page();
  fireEvent.click(await screen.findByText("Revoke"));
  await screen.findByText(/revoked/);
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-tokens/t1", { method: "DELETE" });
});

it("explains when the server has the gateway off", async () => {
  serve([{ enabled: false, max_days: 30, tokens: [] }]);
  page();
  await screen.findByText(/turned Ymer's MCP server off/);
});

it("gives setup for both clients without the token itself", () => {
  const setup = setupText("https://ymer.example/api/mcp");
  expect(setup.claude).toContain("claude mcp add --transport http ymer https://ymer.example/api/mcp");
  expect(setup.claude).toContain("$YMER_MCP_TOKEN");
  expect(setup.codex).toContain('bearer_token_env_var = "YMER_MCP_TOKEN"');
});

const request: McpRequest = {
  request_id: "r1", project_id: "p1", project_title: "Shop", kind: "task_update", status: "pending",
  summary: "Task 'Login': status To do -> Done", created_at: "2026-12-12T10:00:00Z", review_note: null,
  result: null, payload: { status_before: "To do", status: "Done", detail: null, reason: "Tests pass" },
  requested_by: { id: "u1", display_name: "Victor" }, token_name: "Laptop",
};

it("makes a token that may ask for changes", async () => {
  serve([
    { enabled: true, max_days: 30, tokens: [] },
    { token: { ...token, scope: "write" }, secret: "ymr_w" },
    { enabled: true, max_days: 30, tokens: [{ ...token, scope: "write" }] },
  ]);
  page();
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Laptop" } });
  fireEvent.click(screen.getByLabelText(/May ask for changes/));
  fireEvent.click(screen.getByText("Make token"));
  await screen.findByText(/reads, asks for changes/);
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-tokens", { method: "POST", json: { name: "Laptop", scope: "write" } });
});

it("lists what AI tools asked for and applies one", async () => {
  serve(
    [{ enabled: true, max_days: 30, tokens: [token] }, { request: { ...request, status: "applied" } }],
    [[request], []],
  );
  page();
  expect(await screen.findByText(request.summary)).toBeTruthy();
  expect(screen.getByText(/Status: To do → Done/)).toBeTruthy();
  expect(screen.getByText(/asked by Laptop for Victor/)).toBeTruthy();
  fireEvent.click(screen.getByText("Apply"));
  await screen.findByText("Nothing to review.");
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-requests/r1/decision", { method: "POST", json: { decision: "apply" } });
});

it("says that approving does not release", async () => {
  serve(
    [{ enabled: true, max_days: 30, tokens: [] }],
    [[{ ...request, kind: "approval", summary: "Approve: release the working files", payload: { action: "release", reason: "Green" } }]],
  );
  page();
  expect(await screen.findByText("Approve")).toBeTruthy();
  expect(screen.getByText(/only records your answer/)).toBeTruthy();
});
