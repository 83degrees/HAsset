// Synthetic browser check. Requires Playwright and a throwaway TLS keypair.
// Set ASTV_LAN_IPV4 to a private IPv4 address assigned to this test host.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const path = require("node:path");
const { chromium, webkit } = require("playwright");

async function exercise(browser, mode, scheme, host) {
  const fixture = spawn(process.env.ASTV_PY, [
    "-B", "-u", path.join(__dirname, "ingress_browser_fixture.py"),
    mode, scheme, process.env.ASTV_CERT, process.env.ASTV_KEY, host,
  ], { stdio: ["ignore", "pipe", "inherit"] });
  let context;
  try {
    const port = await new Promise((resolve, reject) => {
      fixture.stdout.once("data", value => resolve(value.toString().trim()));
      fixture.once("exit", code => reject(Error(`Fixture exited ${code}`)));
      fixture.once("error", reject);
    });
    const origin = `${scheme}://${host}:${port}`;
    context = await browser.newContext({ ignoreHTTPSErrors: true });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    await page.goto(origin);
    const frame = page.frameLocator('iframe[title="HAsset"]');
    const post = (suffix, action) => Promise.all([
      page.waitForResponse(res => res.request().method() === "POST" && res.url().endsWith(suffix)),
      action(),
    ]).then(([response]) => response);
    const form = frame.locator("#form");
    await form.getByRole("textbox", { name: /^Code/ }).fill("fixture");
    await form.getByRole("textbox", { name: "Display name" }).fill("Original fixture");
    const settingsUrl = new URL("/api/hassio_ingress/fixture/settings/controllers", origin).href;
    const hasStoredSessionCookie = (await context.cookies(settingsUrl))
      .some(cookie => cookie.name === "hasset_settings" && cookie.secure);
    const save = () => form.getByRole("button", { name: "Save", exact: true }).click();
    const response = await post("/controllers/save", save);
    const requestHeaders = await response.request().allHeaders();
    const hasSessionCookie = requestHeaders.cookie?.split(/;\s*/)
      .some(cookie => cookie.startsWith("hasset_settings=")) ?? false;
    const baseline = process.env.ASTV_BASELINE === "1";
    const suppressed = baseline && mode === "core-policy";
    const originClass = requestHeaders.origin === origin ? "same-origin"
      : requestHeaders.origin === "null" ? "null" : "unexpected";
    assert.equal(originClass, suppressed ? "null" : "same-origin");
    if (suppressed) assert.equal(requestHeaders.referer, undefined);
    const lanHttp = scheme === "http" && host !== "127.0.0.1";
    if (lanHttp) assert.equal(hasSessionCookie, false);
    if (scheme === "https") assert.equal(hasStoredSessionCookie, true);
    if (scheme === "http" && !hasSessionCookie) {
      assert.equal(response.status(), 403);
      assert.match(await response.text(), /The form expired/);
      await page.reload();
      await frame.getByText("No records match this view.").waitFor();
      return `Origin ${originClass}; Secure cookie available to URL: ${hasStoredSessionCookie}; no cookie sent; CSRF rejected the write and register stayed empty`;
    }
    assert.equal(hasSessionCookie, true);
    if (mode === "rewritten-host" || (baseline && mode !== "preserved-host")) {
      assert.equal(response.status(), 403);
      assert.match(await response.text(), /The request origin is not allowed/);
      if (mode === "origin-only") assert.equal(requestHeaders.referer, origin + "/");
      await page.reload();
      await frame.getByText("No records match this view.").waitFor();
      return `Origin ${originClass}; Secure cookie sent; origin guard rejected valid-token POST and register stayed empty`;
    }
    assert.equal(response.status(), 303);
    assert(requestHeaders.referer?.startsWith(origin + "/api/hassio_ingress/fixture/"));
    await frame.getByText("Original fixture", { exact: true }).waitFor();
    await frame.getByRole("link", { name: "Edit", exact: true }).click();
    await form.locator('input[name="id"]').waitFor({ state: "attached" });
    await form.getByRole("textbox", { name: "Display name" }).fill("Updated fixture");
    assert.equal((await post("/controllers/save", save)).status(), 303);
    await frame.getByText("Updated fixture", { exact: true }).waitFor();
    const offer = await post("/controllers/delete", () =>
      frame.getByRole("button", { name: "Delete Updated fixture" }).click()
    );
    assert.equal(offer.status(), 200);
    const confirm = frame.getByRole("button", { name: "Confirm deletion" });
    assert.equal((await post("/controllers/delete", () => confirm.click())).status(), 303);
    await frame.getByText("No records match this view.").waitFor();
    return `Origin ${originClass}; Secure cookie sent; CRUD and cleanup passed`;
  } finally {
    if (context) await context.close();
    fixture.kill();
  }
}

(async () => {
  const lanHost = process.env.ASTV_LAN_IPV4;
  if (lanHost === "127.0.0.1") throw new Error("ASTV_LAN_IPV4 must be non-loopback");
  for (const [name, engine, options] of [
    ["Chromium", chromium, process.env.ASTV_CHROMIUM ? { executablePath: process.env.ASTV_CHROMIUM } : {}],
    ["WebKit", webkit, {}],
  ]) {
    const browser = await engine.launch(options);
    try {
      const loopback = [
        ["preserved-host", "https"], ["origin-only", "https"],
        ["rewritten-host", "https"], ["core-policy", "https"],
        ["core-policy", "http"],
      ].map(([mode, scheme]) => [mode, scheme, "127.0.0.1"]);
      const lan = lanHost ? [["core-policy", "http", lanHost], ["core-policy", "https", lanHost]] : [];
      for (const [mode, scheme, host] of [...loopback, ...lan]) {
        const location = host === "127.0.0.1" ? "loopback" : "private IPv4";
        console.log(`${name} ${scheme} ${location} ${mode}: ${await exercise(browser, mode, scheme, host)}`);
      }
    } finally {
      await browser.close();
    }
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
