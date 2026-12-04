#!/usr/bin/env node

import { mkdir, writeFile } from "node:fs/promises";
import { basename, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { chromium } from "playwright";


export const DEFAULT_BUDGETS = Object.freeze({
  lcpMs: 2500,
  cls: 0.1,
  tbtMs: 200,
});

export const SCENARIOS = Object.freeze([
  { id: "mobile-320", width: 320, height: 844 },
  { id: "mobile-375", width: 375, height: 844 },
  { id: "mobile-390", width: 390, height: 844 },
  { id: "tablet-768", width: 768, height: 1024 },
  { id: "desktop-1440", width: 1440, height: 1000 },
  { id: "reduced-motion", width: 390, height: 844, reducedMotion: "reduce" },
  { id: "no-webgl", width: 390, height: 844, noWebgl: true },
  { id: "blocked-analytics", width: 390, height: 844, blockAnalytics: true },
]);

export const ANALYTICS_HOSTS = Object.freeze([
  "www.googletagmanager.com",
  "www.google-analytics.com",
  "region1.google-analytics.com",
  "static.cloudflareinsights.com",
  "cloudflareinsights.com",
  "app.posthog.com",
  "us.i.posthog.com",
  "eu.i.posthog.com",
]);

export const ALLOWED_SITE_SUFFIXES = Object.freeze(["re8ch.com", "phonaid.com", "pages.dev"]);

export function validateTarget(rawUrl) {
  const target = new URL(rawUrl);
  if (target.protocol !== "https:") throw new Error("--url must use HTTPS");
  const host = target.hostname.toLowerCase();
  if (!ALLOWED_SITE_SUFFIXES.some((suffix) => host === suffix || host.endsWith(`.${suffix}`))) {
    throw new Error(`--url host is outside the reviewed public-site suffixes: ${host}`);
  }
  if (target.username || target.password) throw new Error("--url must not contain credentials");
  return target;
}

export function isPrivateRequestUrl(rawUrl) {
  const host = new URL(rawUrl).hostname.toLowerCase().replace(/^\[|\]$/g, "");
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  if (host.includes(":")) {
    return host === "::" || host === "::1" || host.startsWith("fc") || host.startsWith("fd")
      || /^fe[89ab]/.test(host) || host.startsWith("::ffff:127.") || host.startsWith("::ffff:10.")
      || host.startsWith("::ffff:192.168.");
  }
  const octets = host.split(".").map(Number);
  if (octets.length !== 4 || octets.some((item) => !Number.isInteger(item) || item < 0 || item > 255)) return false;
  const [a, b] = octets;
  return a === 0 || a === 10 || a === 127 || a >= 224
    || (a === 100 && b >= 64 && b <= 127)
    || (a === 169 && b === 254)
    || (a === 172 && b >= 16 && b <= 31)
    || (a === 192 && b === 168)
    || (a === 198 && (b === 18 || b === 19));
}

export function evaluateResult(result, enforceBudgets = false, budgets = DEFAULT_BUDGETS) {
  const failures = [];
  if (result.status < 200 || result.status >= 400) failures.push(`document returned HTTP ${result.status}`);
  if (!result.contentType.toLowerCase().includes("text/html")) failures.push(`document MIME is ${result.contentType || "missing"}`);
  if (result.pageErrors.length) failures.push(`${result.pageErrors.length} uncaught page error(s)`);
  if (result.consoleErrors.length) failures.push(`${result.consoleErrors.length} console error(s)`);
  if (result.horizontalOverflow > 1) failures.push(`horizontal overflow is ${result.horizontalOverflow}px`);
  if (result.visibleTextLength < 80) failures.push(`visible body text is only ${result.visibleTextLength} characters`);
  if (result.scenario === "reduced-motion" && !result.reducedMotionMatched) failures.push("prefers-reduced-motion did not match");
  if (enforceBudgets) {
    if (result.metrics.lcpMs > budgets.lcpMs) failures.push(`LCP ${result.metrics.lcpMs}ms exceeds ${budgets.lcpMs}ms`);
    if (result.metrics.cls > budgets.cls) failures.push(`CLS ${result.metrics.cls} exceeds ${budgets.cls}`);
    if (result.metrics.tbtMs > budgets.tbtMs) failures.push(`TBT ${result.metrics.tbtMs}ms exceeds ${budgets.tbtMs}ms`);
  }
  return failures;
}

export function summary(results) {
  return {
    passed: results.every((item) => item.failures.length === 0),
    scenarios: results.length,
    failedScenarios: results.filter((item) => item.failures.length).map((item) => item.scenario),
  };
}

export function shouldIgnoreConsoleError(message, scenario) {
  return scenario.blockAnalytics === true && message.includes("ERR_BLOCKED_BY_CLIENT");
}

async function installObservers(page, noWebgl) {
  await page.addInitScript(({ disableWebgl }) => {
    globalThis.__re8chVitals = { cls: 0, lcpMs: 0, tbtMs: 0 };
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (!entry.hadRecentInput) globalThis.__re8chVitals.cls += entry.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
    new PerformanceObserver((list) => {
      const entries = list.getEntries();
      if (entries.length) globalThis.__re8chVitals.lcpMs = entries.at(-1).startTime;
    }).observe({ type: "largest-contentful-paint", buffered: true });
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) globalThis.__re8chVitals.tbtMs += Math.max(0, entry.duration - 50);
    }).observe({ type: "longtask", buffered: true });
    if (disableWebgl) {
      const original = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function getContext(type, ...args) {
        if (["webgl", "webgl2", "experimental-webgl"].includes(String(type).toLowerCase())) return null;
        return original.call(this, type, ...args);
      };
    }
  }, { disableWebgl: noWebgl });
}

async function runScenario(browser, targetUrl, outputDirectory, scenario, enforceBudgets) {
  const context = await browser.newContext({
    viewport: { width: scenario.width, height: scenario.height },
    reducedMotion: scenario.reducedMotion,
    extraHTTPHeaders: scenario.id === "blocked-analytics" ? { "Save-Data": "on" } : undefined,
  });
  const page = await context.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const blockedRequests = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !shouldIgnoreConsoleError(message.text(), scenario)) {
      consoleErrors.push(message.text());
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.route("**/*", async (route) => {
    const requestUrl = route.request().url();
    const host = new URL(requestUrl).hostname;
    if (isPrivateRequestUrl(requestUrl)) {
      blockedRequests.push({ url: requestUrl, reason: "private-network" });
      await route.abort("blockedbyclient");
    } else if (scenario.blockAnalytics && ANALYTICS_HOSTS.some((item) => host === item || host.endsWith(`.${item}`))) {
      blockedRequests.push({ url: requestUrl, reason: "analytics" });
      await route.abort("blockedbyclient");
    } else {
      await route.continue();
    }
  });
  await installObservers(page, scenario.noWebgl === true);
  let response;
  try {
    response = await page.goto(targetUrl, { waitUntil: "networkidle", timeout: 45_000 });
    await page.waitForTimeout(1_000);
  } catch (error) {
    pageErrors.push(`navigation: ${error.message}`);
  }
  const diagnostics = await page.evaluate(() => {
    const root = document.documentElement;
    const text = document.body?.innerText?.replace(/\s+/g, " ").trim() || "";
    return {
      horizontalOverflow: Math.max(0, root.scrollWidth - root.clientWidth),
      visibleTextLength: text.length,
      reducedMotionMatched: matchMedia("(prefers-reduced-motion: reduce)").matches,
      metrics: globalThis.__re8chVitals || { cls: 0, lcpMs: 0, tbtMs: 0 },
    };
  }).catch(() => ({
    horizontalOverflow: 0,
    visibleTextLength: 0,
    reducedMotionMatched: false,
    metrics: { cls: 0, lcpMs: 0, tbtMs: 0 },
  }));
  const contentType = response?.headers()["content-type"] || "";
  const result = {
    scenario: scenario.id,
    viewport: { width: scenario.width, height: scenario.height },
    status: response?.status() || 0,
    contentType,
    finalUrl: page.url(),
    consoleErrors,
    pageErrors,
    blockedRequests,
    ...diagnostics,
  };
  result.metrics = {
    cls: Number(result.metrics.cls.toFixed(4)),
    lcpMs: Math.round(result.metrics.lcpMs),
    tbtMs: Math.round(result.metrics.tbtMs),
  };
  result.failures = evaluateResult(result, enforceBudgets);
  await page.screenshot({ path: resolve(outputDirectory, `${scenario.id}.png`), fullPage: true });
  await context.close();
  return result;
}

export async function runGate({ targetUrl, outputDirectory, enforceBudgets = false }) {
  await mkdir(outputDirectory, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const results = [];
  try {
    for (const scenario of SCENARIOS) {
      results.push(await runScenario(browser, targetUrl, outputDirectory, scenario, enforceBudgets));
    }
  } finally {
    await browser.close();
  }
  const report = {
    schemaVersion: "delivery.re8ch.com/public-site-browser-gate/v1",
    targetUrl,
    checkedAt: new Date().toISOString(),
    budgets: { enforced: enforceBudgets, ...DEFAULT_BUDGETS },
    summary: summary(results),
    results,
  };
  await writeFile(resolve(outputDirectory, "browser-gate.json"), `${JSON.stringify(report, null, 2)}\n`);
  return report;
}

async function main() {
  const { values } = parseArgs({
    options: {
      url: { type: "string" },
      output: { type: "string", default: "browser-gate-results" },
      "enforce-budgets": { type: "boolean", default: false },
    },
  });
  if (!values.url) throw new Error("--url is required");
  const target = validateTarget(values.url);
  const report = await runGate({
    targetUrl: target.toString(),
    outputDirectory: resolve(values.output),
    enforceBudgets: values["enforce-budgets"],
  });
  console.log(JSON.stringify(report.summary));
  if (!report.summary.passed) process.exitCode = 1;
}

if (import.meta.url === pathToFileURL(resolve(process.argv[1] || basename(import.meta.url))).href) {
  await main();
}
