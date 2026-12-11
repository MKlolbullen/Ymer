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

test("a wait too short to work stops the start; only the access re-check can be turned off with 0", () => {
  // 0 is not "off" for these: a failing save would be repeated without pause, and no
  // client could answer a re-check in time.
  for (const [name, least] of [
    ["YMER_COLLAB_SAVE_RETRY_MS", 100],
    ["YMER_COLLAB_SAVE_RETRY_MAX_MS", 100],
    ["YMER_COLLAB_REAUTH_TIMEOUT_MS", 1000],
    ["YMER_COLLAB_REAUTH_MS", 1000],
  ] as const) {
    const message = new RegExp(`${name} must be at least ${least} milliseconds`);
    assert.throws(() => loadConfig({ [name]: String(least - 1) }), message, name);
    if (name !== "YMER_COLLAB_REAUTH_MS") assert.throws(() => loadConfig({ [name]: "0" }), message, name);
    assert.doesNotThrow(() => loadConfig({ [name]: String(least) }), name);
  }
  assert.equal(loadConfig({ YMER_COLLAB_REAUTH_MS: "0" }).reauthInterval, 0);
  assert.throws(() => loadConfig({ YMER_COLLAB_REAUTH_MS: "5" }), /or 0 to turn it off/);
  // Giving up at once is a valid way to stop.
  assert.equal(loadConfig({ YMER_COLLAB_SHUTDOWN_GRACE_MS: "0" }).shutdownGrace, 0);
});

test("a wait longer than a timer can hold stops the start", () => {
  // Node turns a timer delay above 2147483647 ms (about 24.8 days) into 1 ms: a save
  // retry that long would repeat a failing save every millisecond, and a shutdown wait
  // that long would give up at once.
  for (const name of [
    "YMER_COLLAB_SAVE_RETRY_MS",
    "YMER_COLLAB_SAVE_RETRY_MAX_MS",
    "YMER_COLLAB_REAUTH_MS",
    "YMER_COLLAB_REAUTH_TIMEOUT_MS",
    "YMER_COLLAB_SHUTDOWN_GRACE_MS",
  ]) {
    assert.throws(() => loadConfig({ [name]: "2147483648" }), new RegExp(`${name} must be at most 2147483647 milliseconds`), name);
    assert.throws(() => loadConfig({ [name]: "1e12" }), new RegExp(name), name);
    assert.doesNotThrow(() => loadConfig({ [name]: "2147483647" }), name);
  }
});
