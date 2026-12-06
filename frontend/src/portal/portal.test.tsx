import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { eventTitle, type CustomerEvent } from "./api";
import { Timeline } from "./PortalPage";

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
});
