import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { McpAccessPage, setupText, type McpToken } from "./McpAccessPage";

vi.mock("@/lib/api", () => ({ api: vi.fn(), apiOrigin: (path: string) => path }));

const token: McpToken = {
  id: "t1", name: "Laptop", prefix: "ymr_abcdef", scope: "read", factory_ids: null,
  created_at: "2026-12-11T10:00:00Z", expires_at: "2099-01-10T10:00:00Z", last_used_at: null,
  revoked_at: null, active: true, mine: true,
};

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
  vi.mocked(api)
    .mockResolvedValueOnce({ enabled: true, max_days: 30, tokens: [] })
    .mockResolvedValueOnce({ token, secret: "ymr_secret-value" })
    .mockResolvedValueOnce({ enabled: true, max_days: 30, tokens: [token] });
  page();
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Laptop" } });
  fireEvent.click(screen.getByText("Make token"));
  expect((await screen.findByLabelText("New token")).textContent).toBe("ymr_secret-value");
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-tokens", { method: "POST", json: { name: "Laptop" } });
  await screen.findByText("Revoke");
  expect(screen.getByText("ymr_abcdef…")).toBeTruthy();
});

it("revokes a token", async () => {
  vi.mocked(api)
    .mockResolvedValueOnce({ enabled: true, max_days: 30, tokens: [token] })
    .mockResolvedValueOnce({ token: { ...token, active: false } })
    .mockResolvedValueOnce({ enabled: true, max_days: 30, tokens: [{ ...token, active: false, revoked_at: "2026-12-11T11:00:00Z" }] });
  page();
  fireEvent.click(await screen.findByText("Revoke"));
  await screen.findByText(/revoked/);
  expect(api).toHaveBeenCalledWith("/workspaces/ws1/mcp-tokens/t1", { method: "DELETE" });
});

it("explains when the server has the gateway off", async () => {
  vi.mocked(api).mockResolvedValueOnce({ enabled: false, max_days: 30, tokens: [] });
  page();
  await screen.findByText(/turned Ymer's MCP server off/);
});

it("gives setup for both clients without the token itself", () => {
  const setup = setupText("https://ymer.example/api/mcp");
  expect(setup.claude).toContain("claude mcp add --transport http ymer https://ymer.example/api/mcp");
  expect(setup.claude).toContain("$YMER_MCP_TOKEN");
  expect(setup.codex).toContain('bearer_token_env_var = "YMER_MCP_TOKEN"');
});
