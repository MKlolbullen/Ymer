import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { LivePreview } from "./api";
import { LivePreviewPanel } from "./LivePreviewPanel";

const preview = (extra: Partial<LivePreview>): LivePreview => ({
  id: "p1",
  release_number: 2,
  status: "queued",
  simulated: false,
  error: null,
  log: null,
  url: null,
  created_at: new Date().toISOString(),
  ready_at: null,
  expires_at: null,
  stopped_at: null,
  stop_reason: null,
  ...extra,
});

const props = { release: 2, onStart: vi.fn(), busy: false, buttonClass: "", quietClass: "" };

describe("live preview panel", () => {
  it("follows a preview while it starts", () => {
    render(<LivePreviewPanel {...props} preview={preview({ status: "building" })} />);
    expect(screen.getByRole("status").textContent).toContain("Building the app's container");
    expect(screen.queryByRole("button", { name: "Preview the app" })).toBeNull();
  });

  it("shows the running app in a frame and in a new tab", () => {
    const url = "https://abc.apps.example.com/?ymer_preview_token=t";
    render(<LivePreviewPanel {...props} onStop={vi.fn()} preview={preview({ status: "running", url })} />);
    expect(screen.getByTitle("Live preview of release 2").getAttribute("src")).toBe(url);
    expect(screen.getByRole("link", { name: /Open in a new tab/ }).getAttribute("href")).toBe(url);
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy();
  });

  it("says why it failed and offers another try; another release's preview is named", () => {
    const { unmount } = render(
      <LivePreviewPanel {...props} preview={preview({ status: "failed", error: "The app's image did not build.", log: "pip: no such package" })} />,
    );
    expect(screen.getByRole("alert").textContent).toContain("did not build");
    expect(screen.getByText("pip: no such package")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Preview the app" })).toBeTruthy();
    unmount();
    render(<LivePreviewPanel {...props} preview={preview({ status: "running", release_number: 1, url: "https://x" })} />);
    expect(screen.getByText(/Release 1 is in the preview now/)).toBeTruthy();
  });
});
