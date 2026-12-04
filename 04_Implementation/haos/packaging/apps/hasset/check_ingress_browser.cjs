// Synthetic browser check. Requires Playwright and a throwaway loopback TLS keypair.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const path = require("node:path");
const { chromium, webkit } = require("playwright");

async function exercise(browser, mode) {
  const fixture = spawn(process.env.ASTV_PY, [
    "-B", "-u", path.join(__dirname, "ingress_browser_fixture.py"),
    mode, process.env.ASTV_CERT, process.env.ASTV_KEY,
  ], { stdio: ["ignore", "pipe", "inherit"] });
  let context;
  try {
    const port = await new Promise((resolve, reject) => {
      fixture.stdout.once("data", value => resolve(value.toString().trim()));
      fixture.once("exit", code => reject(Error(`Fixture exited ${code}`)));
      fixture.once("error", reject);
    });
    const origin = `https://127.0.0.1:${port}`;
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
    const save = () => form.getByRole("button", { name: "Save", exact: true }).click();
    const response = await post("/controllers/save", save);
    const requestHeaders = await response.request().allHeaders();
    assert.equal(requestHeaders.origin, origin);
    assert(requestHeaders.cookie.includes("hasset_settings="));
    if (mode !== "preserved-host") {
      assert.equal(response.status(), 403);
      assert.match(await response.text(), /The request origin is not allowed/);
      if (mode === "origin-only") assert.equal(requestHeaders.referer, origin + "/");
      await page.reload();
      await frame.getByText("No records match this view.").waitFor();
      return "origin guard rejected valid-token POST; register stayed empty";
    }
    assert.equal(response.status(), 303);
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
    return "CRUD and cleanup passed";
  } finally {
    if (context) await context.close();
    fixture.kill();
  }
}

(async () => {
  for (const [name, engine, options] of [
    ["Chromium", chromium, process.env.ASTV_CHROMIUM ? { executablePath: process.env.ASTV_CHROMIUM } : {}],
    ["WebKit", webkit, {}],
  ]) {
    const browser = await engine.launch(options);
    try {
      for (const mode of ["preserved-host", "origin-only", "rewritten-host"]) {
        console.log(`${name} ${mode}: ${await exercise(browser, mode)}`);
      }
    } finally {
      await browser.close();
    }
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
