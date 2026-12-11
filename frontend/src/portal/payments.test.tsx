import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { eventTitle, type CustomerEvent } from "./api";
import { money, recallReturn, type Payment } from "./billing";
import { CustomerPayments } from "./Payments";

const payment = (extra: Partial<Payment>): Payment => ({
  id: "11111111-1111-1111-1111-111111111111",
  title: "Deposit",
  description: "Half up front.",
  amount: 125000,
  currency: "usd",
  amount_text: "1,250.00 USD",
  kind: "one_time",
  interval: null,
  gate: "approve",
  status: "open",
  provider: "stripe",
  provider_label: "Stripe",
  paid_at: null,
  canceled_at: null,
  cancel_at_period_end: false,
  current_period_end: null,
  created_at: new Date().toISOString(),
  can_pay: true,
  can_manage: false,
  failed: false,
  ...extra,
});

function wrap(children: ReactNode) {
  return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>;
}

afterEach(cleanup);

describe("payments", () => {
  it("shows amounts in their currency's smallest unit", () => {
    expect(money(125050, "usd")).toMatch(/1,?250\.50/);
    expect(money(5000, "jpy")).toMatch(/5,?000/);
    // ISK is stored in hundredths, like the server does, though shown whole.
    expect(money(10000, "isk")).toMatch(/100/);
    expect(money(10000, "isk")).not.toMatch(/10,?000/);
    // A fraction the server accepted is shown, not rounded away.
    expect(money(10050, "isk")).toMatch(/100[.,]50/);
  });

  it("names payment events from the reader's side", () => {
    const base: CustomerEvent = { id: "1", kind: "payment_received", author: "customer", name: null, body: "", release: null, at: "" };
    expect(eventTitle(base, "customer")).toBe("You paid");
    expect(eventTitle(base, "team")).toBe("Customer paid");
    expect(eventTitle({ ...base, kind: "payment_requested", author: "team", name: "Ada" }, "customer")).toBe("Ada asked for a payment");
  });

  it("opens the provider's checkout without sending the private link anywhere", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ url: "https://checkout.stripe.com/c/pay/cs_1" }), { status: 200 }));
    const assign = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const original = window.location;
    Object.defineProperty(window, "location", { value: { ...original, assign }, configurable: true });
    try {
      render(wrap(<CustomerPayments token="secret-token" payments={[payment({})]} card="" button="" plain="" />));
      expect(screen.getByText("Work starts once it is paid.")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Pay 1,250.00 USD" }));
      await waitFor(() => expect(assign).toHaveBeenCalledWith("https://checkout.stripe.com/c/pay/cs_1"));
      const [url, init] = fetch.mock.calls[0]!;
      expect(String(url)).toMatch(/\/portal\/secret-token\/payments\/11111111-1111-1111-1111-111111111111\/checkout$/);
      expect(init.credentials).toBe("omit");
      // The way back is remembered in this tab only.
      expect(recallReturn("11111111-1111-1111-1111-111111111111")).toBe("secret-token");
    } finally {
      Object.defineProperty(window, "location", { value: original, configurable: true });
      vi.unstubAllGlobals();
    }
  });

  it("offers to manage a running subscription and hides paid ones' buttons", () => {
    render(
      wrap(
        <CustomerPayments
          token="t"
          payments={[
            payment({ id: "a", status: "paid", can_pay: false, title: "Deposit" }),
            payment({ id: "b", kind: "recurring", interval: "month", status: "active", can_pay: false, can_manage: true, title: "Hosting", current_period_end: "2027-01-11T00:00:00Z" }),
          ]}
          card=""
          button=""
          plain=""
        />,
      ),
    );
    expect(screen.queryByRole("button", { name: /^Pay/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Manage subscription/ })).toBeTruthy();
    expect(screen.getByText(/Renews on/)).toBeTruthy();
  });
});
