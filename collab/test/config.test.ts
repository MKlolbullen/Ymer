import assert from "node:assert/strict";
import { test } from "node:test";

import { loadConfig } from "../src/config.ts";

test("retries, re-checks and the shutdown wait have defaults that fit a container", () => {
  const config = loadConfig({});
  assert.equal(config.saveRetry, 1000);
  assert.equal(config.saveRetryMax, 30_000);
  assert.equal(config.reauthInterval, 60_000);
  assert.equal(config.reauthTimeout, 20_000);
  // Docker stops a container 10 seconds after SIGTERM.
  assert.ok(config.shutdownGrace < 10_000);
});

test("an empty setting means the default, and 0 turns the access re-check off", () => {
  assert.equal(loadConfig({ YMER_COLLAB_REAUTH_MS: "" }).reauthInterval, 60_000);
  assert.equal(loadConfig({ YMER_COLLAB_REAUTH_MS: "0" }).reauthInterval, 0);
  assert.equal(loadConfig({ YMER_COLLAB_SAVE_RETRY_MS: "250" }).saveRetry, 250);
});

test("a duration that is not a number stops the start and names the setting", () => {
  // Number("1m") is NaN, and a timer with a NaN interval fires every millisecond.
  for (const name of [
    "YMER_COLLAB_SAVE_RETRY_MS",
    "YMER_COLLAB_SAVE_RETRY_MAX_MS",
    "YMER_COLLAB_REAUTH_MS",
    "YMER_COLLAB_REAUTH_TIMEOUT_MS",
    "YMER_COLLAB_SHUTDOWN_GRACE_MS",
  ]) {
    assert.throws(() => loadConfig({ [name]: "1m" }), new RegExp(name), name);
    assert.throws(() => loadConfig({ [name]: "-5" }), new RegExp(name), name);
  }
});
