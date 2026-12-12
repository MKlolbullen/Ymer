import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { eventTitle, type CustomerEvent } from "./api";
import { LostLinkPage } from "./LostLinkPage";
import { ReleaseDownload, Timeline } from "./PortalPage";

const event = (extra: Partial<CustomerEvent>): CustomerEvent => ({
  id: Math.random().toString(36),
  kind: "message",
  author: "customer",
  name: null,
  body: "",
  release: null,
  at: new Date().toISOString(),
  ...extra,
});

describe("customer portal", () => {
  it("names who did what, from the reader's side", () => {
    const sent = event({ kind: "submitted" });
    expect(eventTitle(sent, "customer")).toBe("You sent the request in");
    expect(eventTitle(sent, "team")).toBe("Customer sent the request in");
    const accepted = event({ kind: "release_accepted", release: 2 });
    expect(eventTitle(accepted, "team")).toBe("Customer accepted release 2");
    const reply = event({ author: "team", name: "Ada" });
    expect(eventTitle(reply, "customer")).toBe("Ada");
    expect(eventTitle(event({ author: "team", kind: "accepted" }), "customer")).toBe("The team took the request on");
  });

  it("shows the conversation with message bodies", () => {
    render(
      <Timeline
        viewer="customer"
        events={[event({ kind: "submitted" }), event({ author: "team", name: "Ada", body: "Looking at it today." })]}
      />,
    );
    expect(screen.getByText("Looking at it today.")).toBeTruthy();
    expect(screen.getByText(/You sent the request in/)).toBeTruthy();
  });

  it("does not ask for a payment the customer can no longer make", () => {
    // Something to pay: the download is held, and the payment opens it.
    const { rerender } = render(<ReleaseDownload token="t" number={2} waitsFor="payment" />);
    expect(screen.getByText("Download after payment").getAttribute("title")).toMatch(/once the payment is made/);
    expect(screen.queryByRole("link")).toBeNull();

    // Held by a refunded or ended payment: no link yet, and nothing about paying.
    rerender(<ReleaseDownload token="t" number={2} waitsFor="team" />);
    const held = screen.getByText("Download on hold");
    expect(held.getAttribute("title")).toMatch(/on hold.*team can open it/);
    expect(held.getAttribute("title")).not.toMatch(/pay/i);
    expect(screen.queryByText("Download after payment")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();

    rerender(<ReleaseDownload token="t" number={2} waitsFor={null} />);
    expect(screen.getByRole("link", { name: "Download" }).getAttribute("href")).toMatch(/\/portal\/t\/releases\/2\/download$/);
  });

  it("asks for a lost link by email without saying whether there are projects", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ sent: true }), { status: 202 }));
    vi.stubGlobal("fetch", fetch);
    try {
      render(<LostLinkPage />);
      fireEvent.change(screen.getByLabelText("Email"), { target: { value: " grace@example.com " } });
      fireEvent.click(screen.getByRole("button", { name: /Email me a new link/ }));
      expect(await screen.findByText("Check your inbox")).toBeTruthy();
      const [url, init] = fetch.mock.calls[0]!;
      expect(String(url)).toMatch(/\/portal\/lost-link$/);
      expect(JSON.parse(init.body)).toEqual({ email: "grace@example.com" });
      expect(init.credentials).toBe("omit");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
