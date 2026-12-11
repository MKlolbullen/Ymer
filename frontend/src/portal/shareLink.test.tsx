import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ShareLink } from "./IntakePage";

const app = vi.hoisted(() => ({ inApp: false }));
vi.mock("@/lib/app", () => ({
  get IN_APP() {
    return app.inApp;
  },
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  app.inApp = false;
});

const link = () => screen.getByLabelText<HTMLInputElement>("Private link").value;

test("in the browser a link to share starts with the page's own address", () => {
  render(<ShareLink path="/intake/tok" />);
  expect(link()).toBe(window.location.origin + "/intake/tok");
});

test("in the phone apps a link to share starts with the Ymer server, not the app's own relay", async () => {
  app.inApp = true;
  const fetch = vi.fn(async () => new Response(JSON.stringify({ server: "https://ymer.example.com/" })));
  vi.stubGlobal("fetch", fetch);
  render(<ShareLink path="/portal/secret" />);
  await waitFor(() => expect(link()).toBe("https://ymer.example.com/portal/secret"));
  expect(fetch).toHaveBeenCalledWith("/__ymer/server", { cache: "no-store" });
});

test("in the phone apps no link is built from the relay's address when the server is not known", async () => {
  app.inApp = true;
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 502 })));
  render(<ShareLink path="/portal/secret" />);
  // The path is still shown, so a link that is shown only once is not lost.
  expect(await screen.findByText("/portal/secret")).toBeTruthy();
  expect(screen.queryByLabelText("Private link")).toBeNull();
  expect(document.body.textContent).not.toContain(window.location.origin);
});
