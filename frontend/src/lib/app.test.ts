import { afterEach, expect, test, vi } from "vitest";

import { appFileUrl, viaRelay } from "./app";

const signed =
  "http://ymer.lan:8080/ymer-files/ws/page/a%20b.png?response-content-type=image%2Fpng&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.resetModules();
});

test("file URLs on the chosen server go through the relay with path and query intact", () => {
  expect(viaRelay(signed, "http://ymer.lan:8080/")).toBe(
    "/ymer-files/ws/page/a%20b.png?response-content-type=image%2Fpng&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc",
  );
  expect(viaRelay("https://ymer.example.com/ymer-files/k?X-Amz-Signature=1", "https://ymer.example.com")).toBe(
    "/ymer-files/k?X-Amz-Signature=1",
  );
});

test("other URLs are left alone", () => {
  // Another origin: the relay would ask the chosen server under the wrong Host.
  expect(viaRelay(signed, "http://192.168.1.10:8080/")).toBe(signed);
  expect(viaRelay("https://example.com/report.pdf", "https://example.com/")).toBe("https://example.com/report.pdf");
  expect(viaRelay("http://ymer.lan:8080/ymer-files/../api/x", "http://ymer.lan:8080/")).toBe(
    "http://ymer.lan:8080/ymer-files/../api/x",
  );
  expect(viaRelay("blob:http://127.0.0.1:47130/x", "http://127.0.0.1:47130/")).toBe("blob:http://127.0.0.1:47130/x");
  expect(viaRelay("/ymer-files/k", "http://ymer.lan:8080/")).toBe("/ymer-files/k");
  expect(viaRelay(signed, null)).toBe(signed);
});

test("the web build keeps file URLs as the server sent them", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  expect(await appFileUrl(signed)).toBe(signed);
  expect(fetch).not.toHaveBeenCalled();
});

test("the phone build asks the relay which server is chosen", async () => {
  vi.stubEnv("VITE_YMER_APP", "mobile");
  const fetch = vi.fn(async () => new Response(JSON.stringify({ server: "http://ymer.lan:8080/" })));
  vi.stubGlobal("fetch", fetch);
  const app = await import("./app");
  expect(app.IN_APP).toBe(true);
  expect(await app.appFileUrl(signed)).toMatch(/^\/ymer-files\/ws\/page\/a%20b\.png\?/);
  expect(await app.appFileUrl("https://elsewhere.example/ymer-files/k")).toBe("https://elsewhere.example/ymer-files/k");
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledWith("/__ymer/server", { cache: "no-store" });
});
