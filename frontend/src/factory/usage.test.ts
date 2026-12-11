import { describe, expect, it } from "vitest";

import { costText, usageTitle, type UsageSummary } from "./api";
import { badges } from "./Models";

const usage = (over: Partial<UsageSummary> = {}): UsageSummary => ({
  calls: 3,
  input_tokens: 300,
  output_tokens: 30,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens: 330,
  cost_usd: 0.42,
  unpriced_calls: 0,
  cost_complete: true,
  estimated_calls: 0,
  reserved_open: 0,
  ...over,
});

describe("costs from the usage ledger", () => {
  it("never shows an unknown price as free", () => {
    expect(costText(usage())).toBe("$0.42");
    expect(costText(usage({ cost_usd: null, unpriced_calls: 3, cost_complete: false }))).toBe("cost unknown");
    expect(costText(usage({ unpriced_calls: 1, cost_complete: false }))).toBe(
      "at least $0.42 (some models have no price)",
    );
    expect(costText(usage({ cost_usd: 0.001 }))).toBe("under $0.01");
    expect(costText(usage({ calls: 0, cost_usd: null }))).toBe("$0");
  });

  it("explains estimated and unpriced calls", () => {
    const title = usageTitle(usage({ estimated_calls: 2, unpriced_calls: 1, cost_complete: false }));
    expect(title).toContain("3 model calls");
    expect(title).toContain("2 without usage from the provider");
    expect(title).toContain("1 on a model with no price");
  });
});

describe("model badges", () => {
  it("say what a model can do and what it costs", () => {
    expect(
      badges({
        id: "codex",
        label: "Codex",
        provider: "openai",
        api: "responses",
        capabilities: ["tools", "thinking", "usage"],
        price: null,
      }),
    ).toEqual(["Responses API", "reasons", "reports usage", "price unknown"]);
    expect(badges({ id: "t", label: "Talker", provider: "openai", tools: false })).toEqual(["plans only, no tools"]);
    expect(
      badges({
        id: "c",
        label: "C",
        provider: "openai",
        capabilities: ["tools"],
        price: { input: 2, output: 8, cache_read: 2, cache_write: 2, source: "x" },
      }),
    ).toEqual(["$2/$8 per M tokens"]);
  });
});
