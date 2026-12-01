import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";

import {
  DEFAULT_BUDGETS,
  SCENARIOS,
  evaluateResult,
  isPrivateRequestUrl,
  shouldIgnoreConsoleError,
  summary,
  validateTarget,
} from "./browser_gate.mjs";


function result(overrides = {}) {
  return {
    scenario: "mobile-390",
    status: 200,
    contentType: "text/html; charset=utf-8",
    pageErrors: [],
    consoleErrors: [],
    horizontalOverflow: 0,
    visibleTextLength: 200,
    reducedMotionMatched: false,
    metrics: { lcpMs: 1200, cls: 0.01, tbtMs: 40 },
    ...overrides,
  };
}

test("scenario matrix covers required browser failure modes", () => {
  assert.deepEqual(SCENARIOS.map((item) => item.width), [320, 375, 390, 768, 1440, 390, 390, 390]);
  assert.ok(SCENARIOS.some((item) => item.reducedMotion === "reduce"));
  assert.ok(SCENARIOS.some((item) => item.noWebgl));
  assert.ok(SCENARIOS.some((item) => item.blockAnalytics));
});

test("functional errors always fail", () => {
  const failures = evaluateResult(result({
    status: 404,
    consoleErrors: ["missing asset"],
    horizontalOverflow: 12,
  }));
  assert.equal(failures.length, 3);
});

test("performance budgets are advisory unless explicitly enforced", () => {
  const slow = result({ metrics: { lcpMs: 4000, cls: 0.2, tbtMs: 500 } });
  assert.deepEqual(evaluateResult(slow, false), []);
  assert.equal(evaluateResult(slow, true, DEFAULT_BUDGETS).length, 3);
});

test("reduced motion scenario proves the media query", () => {
  assert.deepEqual(evaluateResult(result({ scenario: "reduced-motion" })), ["prefers-reduced-motion did not match"]);
});

test("summary identifies failed scenarios", () => {
  assert.deepEqual(summary([
    { scenario: "mobile-390", failures: [] },
    { scenario: "no-webgl", failures: ["uncaught error"] },
  ]), { passed: false, scenarios: 2, failedScenarios: ["no-webgl"] });
});

test("target validation accepts portfolio hosts and rejects private or credentialed URLs", () => {
  assert.equal(validateTarget("https://cn.ledger.re8ch.com/zh-CN/").hostname, "cn.ledger.re8ch.com");
  assert.throws(() => validateTarget("http://ledger.re8ch.com/"), /HTTPS/);
  assert.throws(() => validateTarget("https://127.0.0.1/"), /reviewed public-site/);
  assert.throws(() => validateTarget("https://user:password@re8ch.com/"), /credentials/);
});

test("intentional analytics blocks do not hide unrelated console errors", () => {
  assert.equal(shouldIgnoreConsoleError("net::ERR_BLOCKED_BY_CLIENT", { blockAnalytics: true }), true);
  assert.equal(shouldIgnoreConsoleError("ReferenceError: missing", { blockAnalytics: true }), false);
  assert.equal(shouldIgnoreConsoleError("net::ERR_BLOCKED_BY_CLIENT", { blockAnalytics: false }), false);
});

test("browser requests cannot reach loopback, link-local or private networks", () => {
  for (const url of [
    "http://127.0.0.1/",
    "http://10.0.0.2/",
    "http://100.64.0.1/",
    "http://169.254.169.254/",
    "http://172.31.0.1/",
    "http://192.168.1.1/",
    "http://[::1]/",
    "http://[fd00::1]/",
  ]) assert.equal(isPrivateRequestUrl(url), true, url);
  assert.equal(isPrivateRequestUrl("https://re8ch.com/"), false);
});

test("reusable workflow pins browser image, actions and its own source revision", async () => {
  const workflow = await readFile(resolve("../../../.github/workflows/reusable-public-site-browser-gate.yml"), "utf8");
  assert.match(workflow, /workflow_call:/);
  assert.match(workflow, /mcr\.microsoft\.com\/playwright:v1\.65\.2-noble@sha256:[0-9a-f]{64}/);
  assert.match(workflow, /actions\/checkout@[0-9a-f]{40}/);
  assert.match(workflow, /actions\/upload-artifact@[0-9a-f]{40}/);
  assert.match(workflow, /docker run --rm --init/);
  assert.match(workflow, /repository: \$\{\{ job\.workflow_repository \}\}/);
  assert.match(workflow, /ref: \$\{\{ job\.workflow_sha \}\}/);
  assert.doesNotMatch(workflow, /@main|@master|@v\d/);
});
