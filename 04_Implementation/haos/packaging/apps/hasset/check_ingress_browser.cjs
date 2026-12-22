// Synthetic browser check. Requires Playwright and a throwaway TLS keypair.
// Set ASTV_LAN_IPV4 to a private IPv4 address assigned to this test host.
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const { mkdir } = require("node:fs/promises");
const path = require("node:path");
const readline = require("node:readline");
const { chromium, webkit } = require(process.env.ASTV_PLAYWRIGHT || "playwright");

let excelFixture;
function catalogueFixture() {
  if (excelFixture) return excelFixture;
  const result = spawnSync(process.env.ASTV_PY, ["-B", "-c", [
    "import sys",
    "from hasset.excel_workbooks import write_catalogue",
    "with write_catalogue({'Domains': [('Create', None, None, 'excel_fixture_domain', 'Excel fixture Domain', None)]}) as stream:",
    "    sys.stdout.buffer.write(stream.read())",
  ].join("\n")], { maxBuffer: 1024 * 1024 });
  if (result.status !== 0) throw new Error(result.stderr.toString());
  excelFixture = {
    name: "Fixture.xlsx",
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: result.stdout,
  };
  return excelFixture;
}

async function exerciseBulkPages(frame, openSection, post) {
  const selectPage = "Select all eligible suggestions on this page";
  const deselectPage = "Deselect all suggestions on this page";
  const click = (name, status = 200) => post("/home-assistant/bulk-association", () =>
    frame.getByRole("button", {name, exact: true}).click()).then(result => assert.equal(result.status(), status));
  const count = (entities, devices) =>
    frame.getByText(`${entities} Entity pairs · ${devices} Device pairs`, {exact: true}).waitFor();
  const query = () => frame.getByRole("searchbox");
  const search = async value => {
    await query().fill(value);
    await click("Search");
  };
  const assetEntity = index => "light.sensormaker1_" + String(index).padStart(3, "0");

  async function addManual(observed) {
    await click("Add manual pair");
    await search(assetEntity(104));
    await click("Choose " + assetEntity(104));
    await search(observed);
    await click("Choose " + observed);
    await click("Add to selection");
  }

  await openSection("Bulk Association", "Home Assistant");
  await addManual(assetEntity(1));
  await click("Suggest exact matches");
  await count(1, 0);
  const blocked = frame.getByRole("row").filter({hasText: assetEntity(4)}).filter({hasText: "Entity excluded"});
  await blocked.waitFor();
  assert.equal(await blocked.getByRole("button").count(), 0);

  await click(selectPage, 409);
  await frame.getByRole("alert").filter({hasText: "Page selection would conflict with the batch"}).waitFor();
  await count(1, 0);
  await click("Deselect " + assetEntity(1) + " from " + assetEntity(104));
  await addManual("light.manual_browser");
  await click("Entity suggestions");
  await click(selectPage);
  await count(50, 0);
  await click("Next page");
  await click(selectPage);
  await count(100, 0);
  await click("Next page");
  await click(selectPage, 409);
  await frame.getByRole("alert").filter({hasText: "Review at most 100 new associations"}).waitFor();
  await count(100, 0);
  await click("Previous page");
  await click("Previous page");
  await click(deselectPage);
  await count(51, 0);
  await click("Next page");
  await click(deselectPage);
  await count(1, 0);
  await click("Previous page");
  await click(selectPage);
  await count(50, 0);

  await click("Device suggestions");
  await click(selectPage);
  await count(50, 2);
  await click(deselectPage);
  await count(50, 0);
  await click(selectPage);
  await count(50, 2);
  await click("Entity suggestions");
  await search(assetEntity(1));
  await query().fill("unsubmitted search");
  await click(deselectPage, 409);
  assert.equal(await query().inputValue(), assetEntity(1));
  await frame.getByRole("alert").filter({hasText: "Device selection cleared"}).waitFor();
  await count(49, 1);
  await frame.getByRole("button", {
    name: "Deselect light.manual_browser from " + assetEntity(104), exact: true,
  }).waitFor();
  await click("Search");
  await count(49, 1);
  await click("Review batch");
  await frame.getByRole("button", {name: "Confirm 50 new associations", exact: true}).waitFor();
  return "Bulk Association page actions, blocked rows, cross-page drafts, manual choices, conflicts, limits and Device dependency loss passed";
}

async function exerciseStaged(page, frame, post) {
  const navigation = frame.getByRole("navigation", { name: "Staged catalogue views" });
  const open = name => navigation.getByRole("link", { name, exact: true }).click();
  const heading = name => frame.getByRole("heading", { name, exact: true });
  const button = name => frame.getByRole("button", { name, exact: true });
  const evidenceDir = process.env.ASTV_STAGED_EVIDENCE;
  const engine = page.context().browser().browserType().name();
  async function capture(name) {
    if (!evidenceDir) return;
    await mkdir(evidenceDir, { recursive: true });
    await page.locator('iframe[title="HAsset"]').screenshot({
      path: path.join(evidenceDir, `${engine}-${name}.png`), animations: "disabled", caret: "hide",
    });
  }
  async function expectPost(suffix, action, status) {
    const result = await post(suffix, action);
    assert.equal(result.status(), status, JSON.stringify(result.evidence));
    assert.equal(result.evidence.session_cookie, true);
    assert.equal(result.evidence.origin, "same-origin");
  }
  async function edit(name) {
    await expectPost("/staged/associations", () => button(name).press("Enter"), 200);
  }
  async function commit(count = 1) {
    await edit("Review selected");
    await heading("Confirm staged associations").waitFor();
    await expectPost("/staged/associations/confirm", () => button("Confirm all selected").press("Enter"), 303);
    await frame.getByRole("status").filter({ hasText: `Confirmed ${count} staged association${count === 1 ? "" : "s"}.` }).waitFor();
  }

  await heading("Staged Assets").waitFor();
  await frame.getByRole("link", { name: /_001$/ }).click();
  await frame.getByRole("link", { name: "Review associations for this Asset" }).click();
  const entity = frame.getByRole("checkbox", { name: /^Select light\..*_001 and light\..*_001$/ });
  await entity.press("Space");
  await edit("Apply checked pairs");
  await edit("Widen scope");
  await edit("Next proposal page");
  await frame.getByText("1 selected", { exact: true }).waitFor();
  await commit();
  await heading("Integration coverage").waitFor();
  await frame.getByText("ID matches", { exact: true }).waitFor();
  await capture("desktop-asset-inspection");

  await page.setViewportSize({ width: 390, height: 850 });
  await open("Integrations");
  await frame.getByRole("link", { name: "bridge", exact: true }).click();
  await frame.getByRole("link", { name: "Select an Asset or review associations" }).click();
  await heading("Review associations").waitFor();
  await frame.getByText(/Confirmed Entity link/).first().waitFor();
  await open("Bulk");
  await frame.getByRole("link", { name: "Open Bulk Association" }).click();
  await frame.getByRole("searchbox", { name: "Search proposals" }).fill("_001");
  await edit("Apply search");
  const device = frame.getByRole("checkbox", { name: /^Select .*_001 and / });
  await device.press("Space");
  await edit("Apply checked pairs");
  await commit();
  await heading("Staged Bulk Association").waitFor();
  const document = page.frames().find(item => item.parentFrame() === page.mainFrame());
  assert(await document.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));

  await open("Reconciliation");
  const filters = frame.locator("summary").filter({ hasText: /^Filters$/ });
  await filters.press("Enter");
  assert(await filters.locator("..").evaluate(element => element.open));
  await frame.getByLabel("Status", { exact: true }).selectOption("outstanding");
  const filtered = item => {
    if (item.parentFrame() !== page.mainFrame()) return false;
    const url = new URL(item.url());
    return url.pathname.endsWith("/staged/reconciliation") && url.searchParams.get("disposition") === "outstanding";
  };
  await Promise.all([page.waitForEvent("framenavigated", { predicate: filtered }), button("Apply filters").press("Enter")]);
  const count = async (name, metric) => Number(await frame.getByRole("region", { name })
    .getByText(metric, { exact: true }).locator("..").locator("dd").innerText());
  assert(await count("All findings", "Context") > 0);
  assert.equal(await count("Filtered findings", "Context"), 0);
  assert(await count("Filtered findings", "Total") > 50);
  await frame.getByRole("link", { name: "Review association for this finding" }).first().click();
  await Promise.all([page.waitForEvent("framenavigated", { predicate: filtered }),
    frame.getByRole("link", { name: "Return to Reconciliation" }).click()]);
  assert.equal(await frame.getByLabel("Status", { exact: true }).inputValue(), "outstanding");
  await page.setViewportSize({ width: 1280, height: 800 });
  await capture("desktop-filtered-reconciliation");

  await open("Bulk");
  await frame.getByRole("link", { name: "Open Bulk Association" }).click();
  await edit("Select all 50 on this page");
  await frame.getByText("50 selected", { exact: true }).waitFor();
  await edit("Next proposal page");
  const exact = frame.locator('input[name="proposal"][value^="exact,"]');
  await exact.nth(0).press("Space");
  await exact.nth(1).press("Space");
  await edit("Apply checked pairs");
  await frame.getByText("52 selected", { exact: true }).waitFor();

  await page.setViewportSize({ width: 390, height: 850 });
  await frame.getByRole("searchbox", { name: "Search observed" }).fill("Duplicate Device");
  await frame.getByRole("searchbox", { name: "Search expected" }).fill("_104");
  await edit("Apply endpoint search");
  await frame.getByRole("button", { name: /Duplicate Device.*Entry bridge ·/ }).waitFor();
  await heading("Observed endpoint").evaluate(element => element.scrollIntoView({ block: "start" }));
  await capture("narrow-duplicate-devices");
  await expectPost("/staged/associations", () => frame.getByRole("button", {
    name: /Duplicate Device.*Annex bridge.*duplicate_annex/,
  }).press("Enter"), 200);
  await expectPost("/staged/associations", () => frame.getByRole("button", { name: /_104.*Synthetic model/ }).press("Enter"), 200);
  await frame.getByRole("searchbox", { name: "Search expected" }).fill("");
  await edit("Apply endpoint search");
  await edit("Next expected page");
  const summary = frame.getByRole("region", { name: "Manual pair in progress" });
  await summary.getByText(/Registry key duplicate_annex/).waitFor();
  await summary.getByText(/_104/, { exact: false }).first().waitFor();
  const action = button("Review selected");
  await summary.scrollIntoViewIfNeeded();
  const actionBounds = await action.boundingBox();
  const iframe = await page.locator('iframe[title="HAsset"]').boundingBox();
  assert(actionBounds && iframe && actionBounds.y >= iframe.y && actionBounds.y + actionBounds.height <= iframe.y + iframe.height);
  await capture("narrow-manual-selection");
  await edit("Select manual pair");

  await frame.getByLabel("Pair type", { exact: true }).selectOption("entity");
  await frame.getByRole("searchbox", { name: "Search observed" }).fill("domain_mismatch");
  await frame.getByRole("searchbox", { name: "Search expected" }).fill("_104");
  await edit("Apply endpoint search");
  await expectPost("/staged/associations", () => frame.getByRole("button", { name: /switch\.domain_mismatch/ }).press("Enter"), 200);
  await expectPost("/staged/associations", () => frame.getByRole("button", { name: /^light\..*_104/ }).press("Enter"), 200);
  await summary.getByRole("status").filter({ hasText: "Choose endpoints in the same Entity domain." }).waitFor();
  assert(await button("Select manual pair").isDisabled());
  await frame.getByRole("searchbox", { name: "Search observed" }).fill("manual_browser");
  await edit("Apply endpoint search");
  await expectPost("/staged/associations", () => frame.getByRole("button", { name: /light\.manual_browser/ }).press("Enter"), 200);
  await summary.getByRole("status").filter({ hasText: "Eligible to add" }).waitFor();
  await edit("Select manual pair");
  await frame.getByText("54 selected", { exact: true }).waitFor();
  await edit("Review selected");
  const reviewHeading = heading("Confirm staged associations");
  assert(await reviewHeading.evaluate(element => element.ownerDocument.activeElement === element));
  await frame.getByText("Attached Device belongs to a different Asset.", { exact: true }).waitFor();
  await capture("narrow-conflict-review");
  await expectPost("/staged/associations/confirm", () => button("Confirm all selected").press("Enter"), 303);
  await frame.getByRole("status").filter({ hasText: "Confirmed 54 staged associations." }).waitFor();
  await open("Reconciliation");
  await frame.getByText(/Attached Device belongs to a different Asset/).first().waitFor();
  return "104 synthetic Assets; four entry paths; labelled global and filtered counts; 54-pair batch across proposal pages; duplicate Devices and persistent manual endpoints; keyboard and sticky narrow review; projected conflict, confirmation and reconciliation readback passed";
}

async function exercise(browser, mode, scheme, host, scenario = "legacy") {
  const bulkPages = scenario === "bulk";
  const staged = scenario === "staged";
  const migration = scenario === "migration";
  const fixture = spawn(process.env.ASTV_PY, [
    "-B", "-u", path.join(__dirname, "ingress_browser_fixture.py"),
    mode, scheme, process.env.ASTV_CERT, process.env.ASTV_KEY, host,
  ], {
    stdio: ["ignore", "pipe", "inherit"],
    env: bulkPages ? {...process.env, ASTV_BULK_PAGE_CASE: "1"}
      : staged ? {...process.env, ASTV_STAGED_CASE: "1"}
      : migration ? {...process.env, ASTV_MIGRATION_CASE: "1"} : process.env,
  });
  let context;
  const lines = readline.createInterface({ input: fixture.stdout });
  const output = lines[Symbol.asyncIterator]();
  const nextLine = async (limit = 10000) => {
    let timeout;
    try {
      const item = await Promise.race([
        output.next(),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(Error("Timed out awaiting fixture evidence")), limit);
        }),
      ]);
      if (item.done) throw Error("Fixture closed its evidence stream");
      return item.value;
    } finally {
      clearTimeout(timeout);
    }
  };
  try {
    const port = await nextLine(bulkPages || staged || migration ? 60000 : 10000);
    const origin = `${scheme}://${host}:${port}`;
    context = await browser.newContext({ ignoreHTTPSErrors: true });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    await page.goto(origin);
    const fitFixtureFrame = () => page.locator('iframe[title="HAsset"]').evaluate(async element => {
      const frameWindow = element.contentWindow;
      element.style.width = "100%";
      element.style.height = "80vh";
      // Allow the resized Ingress document to process its media-query change before navigating.
      await new Promise(resolve => frameWindow.requestAnimationFrame(() =>
        frameWindow.requestAnimationFrame(resolve)));
    });
    const reloadFixtureFrame = async () => {
      await page.reload();
      await fitFixtureFrame();
    };
    await fitFixtureFrame();
    const frame = page.frameLocator('iframe[title="HAsset"]');
    const nav = frame.getByRole("navigation", { name: "Sections" });
    const navToggle = frame.getByRole("button", { name: "Navigation", exact: true });
    const openSection = async (destination, group) => {
      if (process.env.ASTV_BASELINE !== "1" && page.viewportSize().width <= 672) {
        await navToggle.waitFor();
        if (await navToggle.getAttribute("aria-expanded") === "false") await navToggle.press("Enter");
      }
      await nav.waitFor();
      if (group) {
        const disclosure = nav.locator("summary").filter({ hasText: group });
        if (process.env.ASTV_BASELINE === "1" && await disclosure.count() === 0) {
          if (destination === "Observation") destination = "Home Assistant";
        } else if (await disclosure.locator("..").getAttribute("open") === null) {
          await disclosure.press("Enter");
        }
      }
      const [document] = await Promise.all([
        page.waitForEvent("framenavigated", { predicate: item => item.parentFrame() === page.mainFrame() }),
        nav.getByRole("link", { name: destination, exact: true }).press("Enter"),
      ]);
      await document.waitForLoadState("domcontentloaded");
    };
    const post = async (suffix, action) => {
      const [line, destination] = await Promise.all([
        nextLine(),
        page.waitForEvent("framenavigated", { predicate: item => item.parentFrame() === page.mainFrame() }),
        action(),
      ]);
      const evidence = JSON.parse(line);
      assert(evidence.path.endsWith(suffix), evidence.path);
      await destination.waitForLoadState("domcontentloaded");
      return { evidence, status: () => evidence.status, text: () => destination.locator("body").innerText() };
    };
    if (bulkPages) return await exerciseBulkPages(frame, openSection, post);
    if (staged) return await exerciseStaged(page, frame, post);
    if (migration) {
      const engine = browser.browserType().name();
      const evidenceDir = process.env.ASTV_STAGED_EVIDENCE;
      const button = name => frame.getByRole("button", {name, exact: true});
      const decisions = frame.getByRole("navigation", {name: "Catalogue decision steps"});
      const chooser = frame.locator('select[name="record"]');
      let endpoint = "/catalogue-migration/intent";
      async function submit(action, suffix = endpoint, expected = 200) {
        const result = await post(suffix, () => action.press("Enter"));
        if (result.status() !== expected) assert.equal(result.status(), expected, await result.text());
        assert.equal(result.evidence.session_cookie, true);
        assert.equal(result.evidence.origin, "same-origin");
      }
      async function choose(label) {
        const option = chooser.getByRole("option", {name: label});
        await chooser.selectOption(await option.getAttribute("value"));
        await submit(button("Open decision"));
      }
      const step = label => submit(decisions.getByRole("button", {name: label, exact: true}));
      const apply = () => submit(button("Apply to draft"));
      const check = name => frame.getByRole("checkbox", {name, exact: true});
      async function capture(name, focus) {
        if (!evidenceDir) return;
        await mkdir(evidenceDir, {recursive: true});
        if (focus) await focus.scrollIntoViewIfNeeded();
        await page.locator('iframe[title="HAsset"]').screenshot({
          path: path.join(evidenceDir, `${engine}-${name}.png`), animations: "disabled", caret: "hide",
        });
      }
      async function integration(name, code, domain) {
        await choose("Add Intended Integration");
        await frame.getByRole("textbox", {name: "Display name"}).fill(name);
        await frame.getByRole("textbox", {name: "Code", exact: true}).fill(code);
        await frame.getByRole("textbox", {name: "HA Integration domain"}).fill(domain);
        await apply();
      }
      async function model(label, concurrent) {
        await choose(label);
        await frame.getByRole("combobox", {name: "Concurrent Integrations"}).selectOption(concurrent);
        for (const name of ["Synthetic lights · lights", "Synthetic bridge · bridge"]) await check(name).check();
        await apply();
      }
      const section = title => frame.locator("summary").filter({hasText: title});
      async function showConsequences() {
        await section("Affected Assets and Expected Entity identities").press("Enter");
        await section(/^sensormaker1_001 ·/).press("Enter");
        await frame.getByText("Retired, ID reserved", {exact: false}).first().waitFor();
        await section("Confirmed Device and Entity links").press("Enter");
        await frame.getByText("Link retained on the same identity.", {exact: false}).first().waitFor();
        await section("Direct Group memberships").press("Enter");
        await frame.getByText("Synthetic migration Group", {exact: true}).waitFor();
        await section("Acceptance dispositions").press("Enter");
        await frame.getByText("Obsolete", {exact: false}).first().waitFor();
        await section("Material comparison evidence").first().press("Enter");
        await frame.getByText("Recorded operands", {exact: true}).first().waitFor();
      }
      await frame.getByRole("heading", {name: "Catalogue migration preflight"}).waitFor();
      await frame.getByText("Database integrity", {exact: true}).waitFor();
      const migrationStatus = mode => frame.getByText(`Catalogue mode is ${mode}.`, {exact: true});
      await frame.getByText("Catalogue mode is legacy. Migration preparation has not been confirmed.",
        {exact: true}).waitFor();
      const legacyPreflightLabels = async () => {
        await frame.getByText("Source schema", {exact: true}).waitFor();
        await frame.getByText("Source inventory", {exact: true}).waitFor();
        await frame.getByRole("heading", {name: "Legacy expectations"}).waitFor();
      };
      await legacyPreflightLabels();
      assert.equal(await frame.getByRole("link", {name: "Review catalogue intent", exact: true}).count(), 0);
      await capture("migration-preflight-legacy");
      await frame.getByRole("link", {name: "Review migration preparation"}).click();
      await frame.getByRole("checkbox", {name: /verified the matching/}).check();
      const preparation = await post("/catalogue-migration/prepare",
        () => frame.getByRole("button", {name: "Confirm preparation"}).press("Enter"));
      assert.equal(preparation.status(), 303, await preparation.text());
      await migrationStatus("staged").waitFor();
      await button("Download staging Analysis v2").waitFor();
      assert.equal(await frame.getByRole("link", {name: "View active catalogue Assets"}).count(), 0);
      await legacyPreflightLabels();
      await frame.getByText(/^Prepared from schema\s+\d+ at\b/).waitFor();
      await capture("migration-preflight-staged-desktop");
      const advance = async seconds => assert.equal((await context.request.get(
        `${origin}/fixture-clock/${seconds}`)).status(), 204);
      await advance(241);
      await frame.getByRole("link", {name: "Review catalogue intent", exact: true}).click();
      await integration("Synthetic lights", "lights", "lights");
      await integration("Synthetic bridge", "bridge", "bridge");
      await step("Model applicability");
      await model("sensormaker1", "no");
      const exclusive = frame.getByRole("table", {name: "Definition applicability matrix"});
      await exclusive.getByRole("columnheader", {name: /^Synthetic lights/}).waitFor();
      await exclusive.getByRole("rowheader", {name: /^Synthetic entity/}).waitFor();
      const lightCell = check("Synthetic entity — Synthetic lights");
      await lightCell.press("Space");
      assert(await lightCell.isChecked());
      await capture("matrix-desktop", exclusive.getByRole("columnheader", {name: "Definition"}));
      await apply();
      await model("sensormaker2", "yes");
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      for (const name of ["Synthetic lights", "Synthetic bridge"]) await check(`Concurrent entity — ${name}`).press("Space");
      await capture("matrix-narrow", frame.getByRole("region", {name: "Scrollable Definition applicability matrix"}));
      await apply();

      await step("Asset selections");
      await choose("sensormaker1 · All active Assets of this Model");
      await frame.getByRole("radio", {name: "Synthetic lights · lights"}).check();
      await check("Apply only these choices to every active Asset of this Model").check();
      await apply();
      await choose("sensormaker1_001");
      await frame.getByText("Ambiguous confirmed evidence", {exact: false}).waitFor();
      await section("Confirmed evidence and provenance").press("Enter");
      await capture("ambiguous-evidence-narrow", section("Confirmed evidence and provenance"));
      await frame.getByRole("radio", {name: "Synthetic bridge · bridge"}).check();
      await apply();
      await choose("sensormaker2_001");
      await check("Synthetic bridge · bridge").check();
      await check("Synthetic lights · lights").check();
      await apply();

      await step("Identity survivors");
      await choose("sensormaker2_001 · Concurrent entity");
      const survivor = frame.getByRole("combobox", {name: "Surviving representation"});
      assert.equal(await survivor.inputValue(), "");
      const survivingOption = survivor.getByRole("option", {name: /→ Synthetic lights/});
      await survivor.selectOption(await survivingOption.getAttribute("value"));
      await frame.getByRole("textbox", {name: "Reason for the survivor decision"}).fill("Preserve the lights identity");
      await capture("survivor-narrow", survivor);
      await apply();
      await step("Held retirements");
      await choose("light.sensormaker1_001");
      await check("Approve this held expectation for retirement").check();
      await frame.getByRole("textbox", {name: "Retirement reason"}).fill("Retire the held expectation and keep its links");
      await apply();

      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();
      async function preview(reason) {
        await step("Review consequences");
        await frame.getByRole("textbox", {name: "Reason", exact: true}).fill(reason);
        await submit(button("Preview migration impact"));
      }
      const save = () => submit(button("Save reviewed intent"), `${endpoint}/confirm`, 303);
      await advance(692);
      await preview("Synthetic activation");
      await showConsequences();
      await capture("intent-identities-desktop", section(/^sensormaker1_001 ·/));
      await capture("intent-links-desktop", section("Confirmed Device and Entity links"));
      await capture("intent-acceptance-desktop", section("Acceptance dispositions"));
      await context.addCookies([{
        name: "hasset_settings", value: "synthetic-legacy-cookie", domain: host, path: "/",
        secure: true, httpOnly: true, sameSite: "Strict",
      }]);
      const otherPage = await context.newPage();
      otherPage.setDefaultTimeout(8000);
      await otherPage.goto(`${origin}/second`);
      const other = otherPage.frameLocator('iframe[title="HAsset"]');
      await other.locator('input[name="code"]').fill("other");
      await other.getByLabel("Display name", {exact: true}).fill("Other App Controller");
      const otherForm = other.locator("form#form");
      const foreignForm = frame.locator('form[action$="/intent/confirm"]');
      const proof = await foreignForm.evaluate(form => Object.fromEntries(new FormData(form)));
      const [rejected, status] = await Promise.all([
        nextLine().then(JSON.parse),
        otherForm.evaluate(async (form, proof) => {
          const prefix = location.pathname.split("/settings/")[0];
          const fields = new URLSearchParams({...proof, _csrf: new FormData(form).get("_csrf")});
          const response = await fetch(`${prefix}/settings/catalogue-migration/intent/confirm`, {
            method: "POST", body: fields, redirect: "error",
          });
          return response.status;
        }, proof),
      ]);
      assert.equal(status, 409);
      assert.equal(rejected.status, 409);
      const [otherWrite] = await Promise.all([
        nextLine().then(JSON.parse),
        other.getByRole("button", {name: "Save", exact: true}).click(),
      ]);
      assert.equal(otherWrite.status, 303);
      assert.equal(otherWrite.session_cookie, true);
      await other.getByRole("row").filter({hasText: "Other App Controller"}).waitFor();
      const cookies = await context.cookies();
      assert(cookies.some(cookie => cookie.name === "hasset_settings" && cookie.path === "/"));
      const scoped = cookies.filter(cookie => cookie.name === "hasset_ingress");
      assert.deepEqual(scoped.map(cookie => cookie.path).sort(),
        ["/api/hassio_ingress/fixture", "/api/hassio_ingress/fixture-second"]);
      assert(scoped.every(cookie => cookie.secure && cookie.httpOnly && cookie.sameSite === "Strict"));
      await advance(909);
      await save();
      await otherPage.close();
      await reloadFixtureFrame();
      await frame.getByRole("link", {name: "Review catalogue intent", exact: true}).click();
      await step("Identity survivors");
      await choose("sensormaker2_001 · Concurrent entity · Reviewed");
      assert.equal(await frame.getByRole("textbox", {name: "Reason for the survivor decision"}).inputValue(),
                   "Preserve the lights identity");
      await frame.getByRole("textbox", {name: "Reason for the survivor decision"}).fill("Confirmed after reviewing saved intent");
      await apply();
      await preview("Revised synthetic activation");
      await save();
      await frame.getByRole("link", {name: /Check the saved activation inventory/}).click();
      await frame.getByText("Page 1 of 3", {exact: true}).waitFor();
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      await frame.getByRole("link", {name: "Review activation confirmation"}).click();
      const confirmation = frame.getByRole("checkbox", {name: /Activate the reviewed catalogue/});
      await confirmation.waitFor();
      await showConsequences();
      await section("Affected Assets and Expected Entity identities").press("Enter");
      const activationLinks = section("Confirmed Device and Entity links");
      assert.notEqual(await activationLinks.locator("..").getAttribute("open"), null);
      await capture("activation-links-narrow", frame.getByText("Entity · light.sensormaker1_001", {exact: true}));
      await capture("activation-acceptance-narrow", section("Material comparison evidence").first());
      await confirmation.check();
      await capture("activation-narrow", button("Confirm catalogue activation"));
      assert.equal((await post("/catalogue-migration/activate",
        () => frame.getByRole("button", {name: "Confirm catalogue activation"}).press("Enter"))).status(), 303);
      await frame.getByText("Catalogue v2 is active.", {exact: true}).waitFor();
      assert.equal(await frame.getByText("Isolated fixture", {exact: false}).count(), 0);
      await reloadFixtureFrame();
      const catalogueTree = frame.getByRole("navigation", {name: "Models and Assets"});
      await catalogueTree.waitFor();
      assert.equal(await frame.getByText("Historical migration preparation").count(), 0);
      await openSection("Settings");
      assert.equal(await frame.getByRole("link", {name: "Catalogue migration preflight"}).count(), 0);
      await openSection("Models and Assets", "Catalogue");
      const search = frame.getByRole("searchbox", {name: "Search catalogue"});
      await search.fill("sensormaker2");
      const existingModel = catalogueTree.getByRole("link", {name: /^Concurrent model/});
      await existingModel.waitFor();
      await existingModel.click();
      await frame.locator(".catalogue-detail h1").waitFor();
      assert.equal(await catalogueTree.isVisible(), false);
      await capture("catalogue-portrait-detail");
      await frame.getByRole("link", {name: "Back to catalogue", exact: true}).click();
      await catalogueTree.waitFor();
      await checkAddButton();
      await capture("beta5-add-menu-narrow", frame.locator(".catalogue-add"));
      await frame.locator(".catalogue-add a").first().press("Escape");
      assert(await frame.locator(".catalogue-add summary").evaluate(button => button === button.ownerDocument.activeElement));
      assert.equal(await search.inputValue(), "sensormaker2");
      await search.fill("");
      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();
      const edit = frame.locator(".catalogue-detail");
      const readySearch = frame.locator("[data-catalogue-search]:enabled");
      async function checkAddButton() {
        const add = frame.locator(".catalogue-add summary");
        const style = await add.evaluate(button => {
          const view = button.ownerDocument.defaultView;
          const css = view.getComputedStyle(button);
          const heading = button.closest(".catalogue-toolbar").querySelector("h2").getBoundingClientRect();
          const box = button.getBoundingClientRect();
          return {size: parseFloat(css.fontSize), start: parseFloat(css.paddingInlineStart),
                  end: parseFloat(css.paddingInlineEnd), height: box.height,
                  aligned: Math.abs(heading.top + heading.height / 2 - box.top - box.height / 2) < 2,
                  fits: box.right <= view.innerWidth && button.scrollWidth <= button.clientWidth};
        });
        assert(style.size < 18 && style.start >= 10 && style.start === style.end && style.height >= 38
               && style.aligned && style.fits, JSON.stringify(style));
        await add.press("Enter");
        const choices = frame.locator(".catalogue-add .nav-panel");
        await choices.waitFor();
        assert.deepEqual(await choices.getByRole("link").allTextContents(), ["Device Class", "Manufacturer", "Model", "Physical Asset"]);
      }
      await checkAddButton();
      await capture("beta5-add-menu-landscape", frame.locator(".catalogue-add"));
      await frame.locator(".catalogue-add a").first().press("Escape");
      async function addRecord(name) {
        await frame.locator(".catalogue-add summary").press("Enter");
        await frame.locator(".catalogue-add").getByRole("link", {name, exact: true}).click();
      }
      await capture("catalogue-landscape");
      await openSection("Reconciliation");
      await frame.getByRole("heading", {name: "Reconciliation", exact: true}).waitFor();
      await openSection("Models and Assets", "Catalogue");
      for (let index = 0; index < 3; index++) {
        const title = ["Hall sensor", "Office sensor", "Utility sensor"][index];
        const assetName = index === 2 ? "West entry unit" : title + " unit";
        await addRecord("Model");
        await edit.locator('[name="manufacturer_id"]').selectOption({label: "maker · Synthetic manufacturer (1–1000)"});
        await edit.locator('[name="device_class_id"]').selectOption({label: "sensor · Synthetic sensor"});
        const deviceClassId = await edit.locator('[name="device_class_id"]').inputValue();
        const manufacturerId = await edit.locator('[name="manufacturer_id"]').inputValue();
        await edit.locator('[name="model_number"]').fill(String(index + 3));
        await edit.locator('[name="display_name"]').fill(title);
        await submit(button("Review generated identifier"), "/models/preview");
        const createdModel = await post("/models/confirm", () => button("Confirm model").press("Enter"));
        assert([200, 303].includes(createdModel.status()), await createdModel.text());
        const modelLink = catalogueTree.locator(".catalogue-record").filter({hasText: title});
        await modelLink.waitFor();
        if (index === 2) {
          await modelLink.evaluate((link, filters) => {
            const url = new URL(link.href);
            const id = url.pathname.split("/").pop();
            url.pathname = url.pathname.replace(/\/models\/[^/]+$/, "/catalogue/assets");
            url.search = new URLSearchParams({model_id: id, ...filters});
            link.ownerDocument.defaultView.location.assign(url);
          }, {device_class_id: deviceClassId, manufacturer_id: manufacturerId});
          await frame.getByRole("link", {name: "Clear catalogue filter"}).waitFor();
          await search.fill(title);
          await modelLink.click();
          await catalogueTree.locator(".catalogue-record[aria-current=page]").filter({hasText: title}).waitFor();
          assert.equal(await readySearch.inputValue(), title);
        }
        const modelRow = modelLink.locator("../..");
        assert.equal(await modelRow.locator(":scope > [data-children]").count(), 0);
        assert.match(await modelLink.textContent(), /\(0\)/);
        await addRecord("Physical Asset");
        assert.match(await edit.locator('select[name="model_id"] option:checked').textContent(), new RegExp(title));
        await edit.locator('[name="sequence"]').fill("1");
        await edit.locator('[name="display_name"]').fill(assetName);
        await submit(button("Review change"), "/assets/preview");
        const createdAsset = await post("/assets/confirm", () => button("Confirm change").press("Enter"));
        assert([200, 303].includes(createdAsset.status()), await createdAsset.text());
        const newAsset = modelRow.locator(".catalogue-record").filter({hasText: assetName});
        await readySearch.waitFor();
        await newAsset.waitFor();
        assert.equal(await newAsset.getAttribute("aria-current"), "page");
      }
      await capture("catalogue-filtered-selection-landscape");
      assert.equal(await readySearch.inputValue(), "Utility sensor");
      assert.equal(await catalogueTree.locator(".catalogue-record").filter({hasText: "Hall sensor"}).count(), 0);
      await edit.getByRole("link", {name: "Edit", exact: true}).click();
      await edit.locator('[name="notes"]').fill("Synthetic review note");
      await submit(button("Save"), "/save", 303);
      await edit.getByText("Synthetic review note", {exact: true}).waitFor();
      await edit.getByRole("link", {name: "Edit", exact: true}).click();
      await edit.getByRole("link", {name: "Cancel", exact: true}).click();
      await edit.getByRole("link", {name: "Edit", exact: true}).waitFor();
      await edit.getByText("Synthetic review note", {exact: true}).waitFor();
      assert.equal(await readySearch.inputValue(), "Utility sensor");
      assert.equal(await catalogueTree.locator(".catalogue-record").filter({hasText: "Hall sensor"}).count(), 0);
      assert.match(await catalogueTree.locator(".catalogue-record[aria-current=page]").textContent(), /West entry unit/);
      await frame.getByRole("link", {name: "Clear catalogue filter"}).click();
      await frame.getByRole("link", {name: "Clear catalogue filter"}).waitFor({state: "hidden"});
      await search.fill("");
      await capture("catalogue-three-assets-landscape");
      const modelRecord = catalogueTree.getByRole("link", {name: /^Synthetic model/});
      await modelRecord.click();
      await frame.getByRole("region", {name: "Model information"}).getByRole("link", {name: "Synthetic manufacturer"}).waitFor();
      await frame.getByRole("region", {name: "Model information"}).getByRole("link", {name: "Synthetic sensor"}).waitFor();
      assert.equal(await frame.getByRole("region", {name: "Related records", exact: true}).count(), 0);
      const attributes = frame.getByRole("region", {name: "Attributes", exact: true});
      assert(await attributes.getByRole("checkbox", {name: "Supports dimming"}).isChecked());
      assert(await attributes.getByRole("checkbox", {name: "Supports dimming"}).isDisabled());
      assert.equal(await attributes.getByRole("checkbox", {name: "Battery powered"}).isChecked(), false);
      assert(await attributes.getByRole("checkbox", {name: "Battery powered"}).isDisabled());
      assert.equal(await attributes.getByRole("checkbox", {name: "Portable"}).count(), 0);
      await attributes.getByText("Not set", {exact: true}).waitFor();
      await frame.getByRole("tab", {name: "Entities", exact: true}).click();
      await frame.getByRole("tabpanel", {name: "Entities"}).getByText("Synthetic entity", {exact: true}).waitFor();
      await capture("beta4-model-definitions");
      await frame.getByRole("tab", {name: "Integrations", exact: true}).click();
      const matrix = frame.getByRole("region", {name: "Definition applicability matrix", exact: true});
      const checked = matrix.getByRole("checkbox", {name: "Synthetic entity — Synthetic lights"});
      const unchecked = matrix.getByRole("checkbox", {name: "Synthetic entity — Synthetic bridge"});
      assert(await checked.isChecked());
      assert(await checked.isDisabled());
      assert.equal(await unchecked.isChecked(), false);
      assert(await unchecked.isDisabled());
      assert(await matrix.getByRole("table").evaluate(table => table.getBoundingClientRect().width < table.parentElement.clientWidth));
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      assert(await matrix.evaluate(region => region.getBoundingClientRect().right <= region.ownerDocument.documentElement.clientWidth));
      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();

      const healthyModel = catalogueTree.getByRole("link", {name: /^Hall sensor \(1\)/});
      const iconColor = link => link.locator(".catalogue-icon").evaluate(icon => icon.ownerDocument.defaultView.getComputedStyle(icon).color);
      assert.equal(await catalogueTree.locator(".catalogue-discrepancy").count(), 0);
      assert.equal(await modelRecord.getAttribute("aria-current"), "page");
      await modelRecord.getByRole("img", {name: "Outstanding discrepancy"}).waitFor();
      assert.equal(await healthyModel.locator(".catalogue-icon-discrepant").count(), 0);
      assert.notEqual(await iconColor(modelRecord), await iconColor(healthyModel));
      const iconContrast = link => link.locator(".catalogue-icon").evaluate(icon => {
        const view = icon.ownerDocument.defaultView;
        const luminance = color => color.match(/[\d.]+/g).slice(0, 3).reduce((total, channel, i) => {
          const value = Number(channel) / 255;
          return total + [.2126, .7152, .0722][i] * (value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
        }, 0);
        let element = icon.parentElement;
        let background = view.getComputedStyle(element).backgroundColor;
        while (background === "rgba(0, 0, 0, 0)") {
          element = element.parentElement;
          background = view.getComputedStyle(element).backgroundColor;
        }
        const values = [luminance(view.getComputedStyle(icon).color), luminance(background)].sort((a, b) => b - a);
        return (values[0] + .05) / (values[1] + .05);
      });
      assert(await iconContrast(modelRecord) >= 3);
      assert(await iconContrast(healthyModel) >= 3);
      assert.equal(await modelRecord.locator(".catalogue-count").textContent(), "(104)");
      const assetRecord = catalogueTree.getByRole("link", {name: /Synthetic expected Device/});
      await assetRecord.waitFor();
      const rowFor = link => link.locator("../..");
      async function expand(link) {
        const disclosure = rowFor(link).locator(":scope > .catalogue-row > [data-disclosure]");
        await disclosure.press("Enter");
        assert.equal(await disclosure.getAttribute("aria-expanded"), "true");
        assert.equal(await modelRecord.getAttribute("aria-current"), "page");
      }
      const assetDisclosure = rowFor(assetRecord).locator(":scope > .catalogue-row > [data-disclosure]");
      assert.equal(await assetDisclosure.getAttribute("aria-expanded"), "false");
      assert.equal(await iconColor(assetRecord), await iconColor(modelRecord));
      assert(await iconContrast(assetRecord) >= 3);
      await assetRecord.getByRole("img", {name: "Outstanding discrepancy"}).waitFor();
      await capture("beta5-discrepancy-icons-and-counts", modelRecord);
      await expand(assetRecord);
      const deviceRow = frame.locator('.catalogue-record[aria-description="Device"]').filter({hasText: "Child"});
      const bridgeBranch = rowFor(assetRecord).locator(":scope > [data-children] > ul > li").filter({has: deviceRow});
      const bridgeRecord = bridgeBranch.locator(":scope > .catalogue-row > .catalogue-record");
      await expand(bridgeRecord);
      const device = bridgeBranch.locator('.catalogue-record[aria-description="Device"]').filter({hasText: "Child"});
      await expand(device);
      const mainEntity = rowFor(device).getByRole("link", {name: /Child.*light.browser_main/});
      const extraEntity = rowFor(device).getByRole("link", {name: /Synthetic auxiliary output with a deliberately wrapped descriptive label/});
      await mainEntity.waitFor();
      await extraEntity.getByRole("img", {name: /Entity has no confirmed association/}).waitFor();
      const connectorRatio = row => row.evaluate(element => {
        const view = element.ownerDocument.defaultView;
        return parseFloat(view.getComputedStyle(element, "::before").height) / element.offsetHeight;
      });
      assert(await connectorRatio(rowFor(extraEntity)) >= .95);
      assert(await connectorRatio(rowFor(mainEntity)) < .95);
      for (const link of [modelRecord, assetRecord, bridgeRecord, device, mainEntity]) {
        assert.equal(await link.locator(".catalogue-icon").count(), 1);
      }
      for (const link of [modelRecord, bridgeRecord, device]) assert.equal(await link.locator("small").count(), 0);
      assert.equal(await mainEntity.locator("small").textContent(), "light.browser_main");
      await search.fill("browser");
      await mainEntity.waitFor();
      await page.setViewportSize({width: 1280, height: 1050});
      await fitFixtureFrame();
      await frame.locator(".topbar").scrollIntoViewIfNeeded();
      await capture("beta2-expanded-tree-and-model");
      const treePosition = await rowFor(mainEntity).boundingBox();
      await rowFor(device).locator(":scope > .catalogue-actions > summary").press("Enter");
      const actions = rowFor(device).locator(":scope > .catalogue-actions .nav-panel");
      await actions.getByText("Device", {exact: true}).waitFor();
      assert.deepEqual(await rowFor(mainEntity).boundingBox(), treePosition);
      assert.equal(await actions.getByRole("link", {name: "Device", exact: true}).count(), 0);
      await capture("beta2-catalogue-row-menu", actions);
      await actions.getByRole("link").first().press("Escape");
      await mainEntity.click();
      await frame.getByText("Observed Device", {exact: true}).waitFor();
      const breadcrumb = frame.getByRole("navigation", {name: "Record breadcrumb"});
      await breadcrumb.getByRole("link", {name: /Synthetic model$/}).waitFor();
      await breadcrumb.getByRole("link", {name: /Bridge$/}).waitFor();
      await breadcrumb.getByRole("link", {name: "Child", exact: true}).waitFor();
      assert.deepEqual(await breadcrumb.locator("small").allTextContents(),
        ["Device Class", "Manufacturer", "Model", "Physical Asset", "Integration", "Device", "Entity"]);
      assert(await breadcrumb.evaluate(nav => [...nav.querySelectorAll("small")].every(type =>
        !type.closest("a,button") && type.ownerDocument.defaultView.getComputedStyle(type).textDecorationLine === "none")
        && [...nav.querySelectorAll("a")].every(link => link.childElementCount === 0)
        && nav.querySelector('[aria-current="page"]').tagName === "SPAN"));
      assert.equal(await breadcrumb.getByRole("link", {name: "Device", exact: true}).count(), 0);
      await capture("beta5-record-name-breadcrumbs", breadcrumb);
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      assert(await breadcrumb.evaluate(nav => nav.scrollWidth <= nav.clientWidth));
      await capture("beta5-record-name-breadcrumbs-narrow", breadcrumb);
      await page.setViewportSize({width: 1280, height: 1050});
      await fitFixtureFrame();
      await breadcrumb.getByRole("link", {name: /Synthetic expected Device$/}).click();
      const assetInformation = frame.getByRole("region", {name: "Asset information"});
      await assetInformation.getByRole("heading", {name: "Model Attributes"}).waitFor();
      assert(await assetInformation.getByRole("checkbox", {name: "Supports dimming"}).isChecked());
      assert(await assetInformation.getByRole("checkbox", {name: "Battery powered"}).isDisabled());
      await assetInformation.getByText("Not set", {exact: true}).waitFor();
      assert.equal(await frame.getByRole("region", {name: "Related records", exact: true}).count(), 0);
      await capture("beta3-asset-information");
      await frame.getByRole("tab", {name: "Integrations", exact: true}).click();
      await frame.getByRole("tabpanel", {name: "Integrations"}).getByRole("radio", {name: "Synthetic bridge"}).waitFor();
      await capture("beta4-asset-integrations");
      await frame.getByRole("tab", {name: "Entities", exact: true}).click();
      const matches = frame.getByRole("tabpanel", {name: "Entities"});
      const actualOnly = matches.getByRole("row").filter({hasText: "light.browser_main"});
      await actualOnly.getByRole("img", {name: /Entity has no confirmed association/}).waitFor();
      assert.equal(await actualOnly.getByRole("cell", {name: "—", exact: true}).count(), 1);
      const rowPosition = await actualOnly.boundingBox();
      await actualOnly.locator("summary").press("Enter");
      const evidenceLink = actualOnly.getByRole("link", {name: "View reconciliation details"});
      await evidenceLink.waitFor();
      assert.deepEqual(await actualOnly.boundingBox(), rowPosition);
      await capture("beta3-expected-entities-overlay");
      await evidenceLink.click();
      await frame.getByRole("heading", {name: "Reconciliation details"}).waitFor();
      await frame.getByRole("link", {name: "Back to Expected Entities"}).click();
      await matches.waitFor();
      const assetLabel = await breadcrumb.locator('[aria-current="page"]').textContent();
      await actualOnly.evaluate(row => {
        const url = new URL(row.ownerDocument.URL);
        const asset = url.pathname.split("/").pop();
        const identity = row.dataset.entityLine.slice("actual-".length);
        url.pathname = url.pathname.replace(/\/assets\/[^/]+$/, "/catalogue/associations");
        url.search = new URLSearchParams({origin: "asset", value: asset, expected_tab: "1", observed: "ha_entity-" + identity});
        row.ownerDocument.defaultView.location.assign(url);
      });
      await frame.getByText("No eligible proposals in this scope.", {exact: true}).waitFor();
      const workspace = frame.locator("#manual-pairing");
      assert.deepEqual(await workspace.locator('select[name="kind"] option').allTextContents(), ["Asset Entity"]);
      assert.equal(await workspace.locator('button[value^="actual:"]').count(), 1);
      assert.equal(await workspace.locator('button[value^="actual:"]').getAttribute("aria-pressed"), "true");
      assert.equal(await workspace.locator('button[value^="target:"]').count(), 0);
      await capture("beta3-actual-only-scoped-workspace", workspace);
      await frame.getByRole("link", {name: "Return to Asset", exact: true}).click();
      await matches.waitFor();
      assert.equal(await breadcrumb.locator('[aria-current="page"]').textContent(), assetLabel);

      await search.fill("");
      await catalogueTree.getByRole("link", {name: /^Concurrent model/}).click();
      await frame.getByRole("heading", {name: "Concurrent model", exact: true}).waitFor();
      await frame.getByRole("tab", {name: "Integrations", exact: true}).click();
      const integrationEdit = frame.getByRole("link", {name: "Edit", exact: true});
      const editHref = await integrationEdit.getAttribute("href");
      assert.match(editHref, /\/catalogue\/model\/[^/]+\/integrations/);
      const [integrationResponse] = await Promise.all([
        page.waitForResponse(response => response.url().endsWith(editHref) && response.request().isNavigationRequest()),
        integrationEdit.click(),
      ]);
      assert.equal(integrationResponse.status(), 200);
      await frame.locator("form[data-applicability]").waitFor();
      const choice = check("Synthetic bridge");
      const bridgeCell = check("Concurrent entity — Synthetic bridge");
      assert(await bridgeCell.isChecked());
      await choice.uncheck();
      await bridgeCell.waitFor({state: "hidden"});
      await choice.check();
      await bridgeCell.waitFor({state: "visible"});
      assert(await bridgeCell.isChecked());
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      await capture("beta4-model-integrations-narrow", frame.getByRole("region", {name: "Definition applicability matrix"}));
      await frame.getByRole("link", {name: "Cancel", exact: true}).click();
      await frame.getByRole("tabpanel", {name: "Integrations"}).waitFor();
      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();

      await catalogueTree.getByRole("link", {name: /^sensormaker2_001/}).click();
      await frame.getByRole("heading", {name: "sensormaker2_001", exact: true}).waitFor();
      await frame.getByRole("tab", {name: "Integrations", exact: true}).click();
      const assetIntegrations = frame.getByRole("tabpanel", {name: "Integrations"});
      assert(await assetIntegrations.getByRole("checkbox", {name: "Synthetic bridge"}).isChecked());
      await frame.getByRole("link", {name: "Edit", exact: true}).click();
      await check("Synthetic bridge").uncheck();
      await frame.getByRole("button", {name: "Save", exact: true}).click();
      await frame.getByRole("heading", {name: "Review Integration changes"}).waitFor();
      await capture("beta4-asset-integration-review");
      await frame.getByRole("link", {name: "Cancel", exact: true}).click();
      assert(await assetIntegrations.getByRole("checkbox", {name: "Synthetic bridge"}).isChecked());

      const referenceCrumb = frame.getByRole("navigation", {name: "Record breadcrumb"});
      const originModel = catalogueTree.getByRole("link", {name: /^Synthetic model/});
      await originModel.click();
      await frame.getByRole("heading", {name: "Synthetic model", exact: true}).waitFor();
      await referenceCrumb.getByRole("link", {name: /Synthetic manufacturer$/}).click();
      await referenceCrumb.locator('[aria-current="page"]').filter({hasText: "Synthetic manufacturer"}).waitFor();
      await catalogueTree.locator('[aria-current="page"]').filter({hasText: "Synthetic manufacturer"}).waitFor();
      await capture("beta4-contextual-manufacturer", referenceCrumb);
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      assert(await referenceCrumb.evaluate(nav => nav.scrollWidth <= nav.clientWidth));
      await capture("beta4-contextual-manufacturer-narrow", referenceCrumb);
      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();
      await referenceCrumb.getByRole("link", {name: /Synthetic sensor$/}).click();
      await referenceCrumb.locator('[aria-current="page"]').filter({hasText: "Synthetic sensor"}).waitFor();
      await catalogueTree.locator('[aria-current="page"]').filter({hasText: "Synthetic sensor"}).waitFor();
      assert.equal(await referenceCrumb.getByRole("listitem").count(), 1);
      await capture("beta4-contextual-device-class", referenceCrumb);

      for (const record of ["Device Class", "Manufacturer"]) {
        if (record === "Manufacturer") {
          await originModel.click();
          await frame.getByRole("heading", {name: "Synthetic model", exact: true}).waitFor();
        }
        await addRecord(record);
        const editor = frame.locator("form#form");
        const code = record === "Device Class" ? "empty" : "spare";
        await editor.locator('[name="code"]').fill(code);
        await editor.locator('[name="display_name"]').fill("Synthetic " + record);
        if (record === "Manufacturer") {
          await editor.locator('[name="model_number_min"]').fill("2001");
          await editor.locator('[name="model_number_max"]').fill("2010");
        }
        await editor.getByRole("button", {name: "Save", exact: true}).click();
        await frame.getByRole("heading", {name: "Synthetic " + record, exact: true}).waitFor();
      }
      await catalogueTree.getByRole("link", {name: /^Synthetic Device Class.*\(0\)/}).waitFor();
      assert.equal(await catalogueTree.getByRole("link", {name: /^Synthetic Manufacturer/}).count(), 0);
      assert.equal(await catalogueTree.locator('[aria-current="page"]').count(), 0);
      await referenceCrumb.locator('[aria-current="page"]').filter({hasText: "Synthetic Manufacturer"}).waitFor();
      assert.equal(await referenceCrumb.getByRole("listitem").count(), 1);
      const manufacturerUrl = await referenceCrumb.evaluate(nav => nav.ownerDocument.URL);
      const manufacturer = new URL(manufacturerUrl).pathname.split("/").at(-1);
      await page.setViewportSize({width: 390, height: 850});
      await fitFixtureFrame();
      assert(await referenceCrumb.evaluate(nav => nav.scrollWidth <= nav.clientWidth));
      await capture("beta4-standalone-manufacturer-narrow", referenceCrumb);
      await page.setViewportSize({width: 1280, height: 900});
      await fitFixtureFrame();
      await addRecord("Model");
      const modelForm = frame.locator("form#form");
      assert.equal(await modelForm.locator('select[name="manufacturer_id"]').inputValue(), manufacturer);
      assert.equal(await modelForm.locator('select[name="device_class_id"]').inputValue(), "");
      await capture("beta4-standalone-model-preselection");
      await modelForm.getByRole("link", {name: "Cancel", exact: true}).click();
      await frame.getByRole("heading", {name: "Synthetic Manufacturer", exact: true}).waitFor();
      await frame.getByRole("link", {name: "Back to catalogue", exact: true}).click();
      await frame.getByRole("heading", {name: "Synthetic model", exact: true}).waitFor();
      return "legacy and staged preflight, active catalogue creation, aged guided save, isolated same-origin App writes and cross-App proof rejection, keyboard matrices, survivor, retirement, saved revision and atomic activation";
    }
    if (scheme === "https" && mode === "core-policy" && process.env.ASTV_BASELINE !== "1") {
      const catalogue = nav.locator("summary").filter({ hasText: "Catalogue" });
      const main = frame.getByRole("main");
      const before = await main.boundingBox();
      await catalogue.press("Enter");
      await nav.getByRole("link", { name: "Models", exact: true }).waitFor();
      assert.deepEqual(await main.boundingBox(), before);
      await catalogue.press("Escape");
      await nav.getByRole("link", { name: "Models", exact: true }).waitFor({ state: "hidden" });
      assert(await catalogue.evaluate(element => element.ownerDocument.activeElement === element));

      await page.setViewportSize({ width: 390, height: 850 });
      await navToggle.waitFor();
      const narrowBefore = await main.boundingBox();
      await navToggle.press("Enter");
      await nav.getByRole("link", { name: "Settings", exact: true }).waitFor();
      assert.deepEqual(await main.boundingBox(), narrowBefore);
      await navToggle.press("Escape");
      await nav.waitFor({ state: "hidden" });
      await page.setViewportSize({ width: 1280, height: 720 });
    }
    const form = frame.locator("#form");
    const openReferenceEditor = async () => {
      const [document] = await Promise.all([
        page.waitForEvent("framenavigated", {predicate: item => item.parentFrame() === page.mainFrame()}),
        frame.getByRole("link", {name: "Add record", exact: true}).press("Enter"),
      ]);
      await document.waitForLoadState("domcontentloaded");
      await form.locator('[name="code"]').waitFor();
    };
    const earlyPolicy = async heading => {
      await frame.getByRole("heading", { name: heading, exact: true }).waitFor();
      await frame.locator('head > link[rel="stylesheet"]').waitFor({ state: "attached" });
      const order = await frame.locator("head > *").evaluateAll(elements =>
        elements.map(element => [element.localName, element.getAttribute("name"),
          element.getAttribute("content"), element.getAttribute("rel")]));
      const policy = order.findIndex(([tag, name, content]) =>
        tag === "meta" && name === "referrer" && content === "same-origin");
      const script = order.findIndex(([tag]) => tag === "script");
      const style = order.findIndex(([tag, , , rel]) => tag === "link" && rel === "stylesheet");
      assert(policy >= 0 && policy < script && policy < style, JSON.stringify(order));
    };
    await form.getByRole("textbox", { name: /^Code/ }).fill("fixture");
    await form.getByRole("textbox", { name: "Display name" }).fill("Original fixture");
    const settingsUrl = new URL("/api/hassio_ingress/fixture/settings/controllers", origin).href;
    const hasStoredSessionCookie = (await context.cookies(settingsUrl))
      .some(cookie => ["hasset_ingress", "hasset_settings"].includes(cookie.name) && cookie.secure);
    const save = () => form.getByRole("button", { name: "Save", exact: true }).click();
    const response = await post("/controllers/save", save);
    const hasSessionCookie = response.evidence.session_cookie;
    const referrerClass = response.evidence.referrer;
    const baseline = process.env.ASTV_BASELINE === "1";
    const suppressed = baseline && mode === "core-policy";
    const originClass = response.evidence.origin;
    assert.equal(originClass, suppressed ? "null" : "same-origin");
    if (suppressed) assert.equal(referrerClass, "none");
    const lanHttp = scheme === "http" && host !== "127.0.0.1";
    if (lanHttp) assert.equal(hasSessionCookie, false);
    if (scheme === "https") assert.equal(hasStoredSessionCookie, true);
    if (scheme === "http" && !hasSessionCookie) {
      assert.equal(response.status(), 403);
      assert.match(await response.text(), /The form expired/);
      await reloadFixtureFrame();
      if (!baseline) await frame.getByRole("link", {name: "Cancel", exact: true}).click();
      await frame.getByText("No records match this view.").waitFor();
      if (!baseline && mode === "core-policy") {
        await openSection("Physical Assets", "Catalogue");
        await frame.getByRole("link", { name: "Add physical asset" }).click();
        await earlyPolicy("Add physical asset");
        const asset = await post("/assets/preview", () =>
          form.getByRole("button", { name: "Suggest a sequence" }).click());
        assert.equal(asset.status(), 403);
        assert.match(await asset.text(), /The form expired/);
        await reloadFixtureFrame();
        await openSection("Settings");
        await frame.getByRole("link", { name: "Domains", exact: true }).click();
        await openReferenceEditor();
        await earlyPolicy("Domains");
        await form.getByRole("textbox", { name: /^Code/ }).fill("binary_sensor");
        await form.getByRole("textbox", { name: "Display name" }).fill("HTTP fixture");
        const domain = await post("/domains/save", save);
        assert.equal(domain.status(), 403);
        assert.match(await domain.text(), /The form expired/);
        await reloadFixtureFrame();
        await openSection("Groups", "Catalogue");
        await frame.getByRole("link", { name: "Add Group", exact: true }).click();
        await earlyPolicy("Add Group");
        const rejected = await post("/groups/new", () => form.evaluate(element => element.submit()));
        assert.equal(rejected.status(), 403);
        assert.match(await rejected.text(), /The form expired/);
        // Exercise the HTTP write boundary independently of the disclosure navigation tests.
        const visitObservation = () => page.frames().find(item => item.parentFrame() === page.mainFrame())
          .goto(new URL("/api/hassio_ingress/fixture/home-assistant", origin).href);
        await visitObservation();
        await earlyPolicy("Home Assistant");
        const refresh = await post("/home-assistant/refresh", () =>
          frame.getByRole("button", {name: "Refresh from Home Assistant"}).click());
        assert.equal(refresh.status(), 403);
        assert.match(await refresh.text(), /The form expired/);
        for (const route of ["preview", "confirm"]) {
          await visitObservation();
          await earlyPolicy("Home Assistant");
          const blocked = await post('/reconciliation/' + route, () =>
            frame.locator('form[action$="/home-assistant/refresh"]').evaluate((element, suffix) => {
              element.action = element.action.replace('/home-assistant/refresh', '/reconciliation/' + suffix);
              element.requestSubmit();
            }, route));
          assert.equal(blocked.status(), 403);
          assert.equal(blocked.evidence.session_cookie, false);
        }
        await reloadFixtureFrame();
        await openSection("Settings");
        await frame.getByRole("link", { name: "Excel interchange", exact: true }).click();
        await earlyPolicy("Excel interchange");
        await frame.getByLabel("Catalogue workbook").setInputFiles(catalogueFixture());
        const excel = await post("/excel/upload", () =>
          frame.getByRole("button", { name: "Upload for review" }).click());
        assert.equal(excel.status(), 403);
        assert.equal(excel.evidence.session_cookie, false);
      }
      return `Origin ${originClass}; Secure cookie available to URL: ${hasStoredSessionCookie}; no cookie sent; CSRF rejected the write and register stayed empty`;
    }
    assert.equal(hasSessionCookie, true, `Secure cookie missing at the outer hop on ${scheme} ${host} ${mode}, status ${response.status()}`);
    if (mode === "rewritten-host" || (baseline && mode !== "preserved-host")) {
      assert.equal(response.status(), 403);
      assert.match(await response.text(), /The request origin is not allowed/);
      if (mode === "origin-only") assert.equal(referrerClass, "origin");
      await reloadFixtureFrame();
      if (!baseline) await frame.getByRole("link", {name: "Cancel", exact: true}).click();
      await frame.getByText("No records match this view.").waitFor();
      return `Origin ${originClass}; Secure cookie sent; origin guard rejected valid-token POST and register stayed empty`;
    }
    assert.equal(response.status(), 303);
    assert.equal(referrerClass, "ingress");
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
    if (!baseline && mode === "core-policy" && scheme === "https") {
      await openSection("Settings");
      const theme = frame.getByRole("combobox", {name: "Theme", exact: true});
      await theme.selectOption("dark");
      await openSection("Overview");
      assert.equal(await frame.locator("html").getAttribute("data-theme"), "dark");
      await openSection("Settings");
      assert.equal(await theme.inputValue(), "dark");
      await theme.selectOption("light");
      assert.equal(await frame.locator("html").getAttribute("data-theme"), "light");
      await theme.selectOption("system");

      await openSection("Models", "Catalogue");
      const main = frame.getByRole("main");
      const beforeFilter = await main.boundingBox();
      const filters = frame.getByText("Filters", {exact: true});
      await filters.press("Enter");
      await frame.getByRole("button", {name: "Apply filters", exact: true}).waitFor();
      assert.deepEqual(await main.boundingBox(), beforeFilter);
      await filters.press("Escape");
      await frame.getByRole("button", {name: "Apply filters", exact: true}).waitFor({state: "hidden"});
      const registerOptions = frame.getByText("Display options", {exact: true});
      await registerOptions.press("Enter");
      const column = frame.getByRole("checkbox", {name: "Manufacturer", exact: true});
      await column.uncheck();
      await frame.getByRole("columnheader", {name: "Manufacturer", exact: true}).waitFor({state: "hidden"});
      await registerOptions.press("Escape");
      await frame.getByRole("columnheader", {name: "Name", exact: true}).getByRole("link").press("Enter");
      await frame.locator('th[aria-sort="ascending"]').getByRole("link", {name: "Name", exact: true}).waitFor();
      await frame.getByRole("columnheader", {name: "Manufacturer", exact: true}).waitFor({state: "hidden"});
      await registerOptions.press("Enter");
      await frame.getByRole("button", {name: "Reset display options", exact: true}).press("Enter");
      await frame.getByRole("columnheader", {name: "Manufacturer", exact: true}).waitFor();

      await frame.getByRole("link", { name: "Add model" }).click();
      await form.locator('[name="manufacturer_id"]').selectOption({ label: "test · Browser fixture (-100–100)" });
      await form.locator('[name="device_class_id"]').selectOption({ label: "class · Browser class" });
      await form.locator('[name="model_number"]').fill("101");
      await form.locator('[name="display_name"]').fill("Browser model");
      assert.equal((await post("/models/preview", () =>
        form.getByRole("button", { name: "Load fields" }).press("Enter"))).status(), 200);
      await form.getByLabel("Fixture switch (required)").selectOption("0");
      const review = () => form.getByRole("button", { name: "Review generated identifier" }).click();
      const invalid = await post("/models/preview", review);
      assert.equal(invalid.status(), 400);
      assert.match(await invalid.text(), /outside the manufacturer/);
      assert.equal(await form.getByLabel("Fixture switch (required)").inputValue(), "0");
      await form.locator('[name="model_number"]').fill("2");
      await form.locator('[name="model_number"]').fill("1");
      await frame.getByText("Proposed identifier classtest1", {exact: true}).waitFor();
      assert.equal(await form.getByLabel("Fixture switch (required)").inputValue(), "0");
      const preview = await post("/models/preview", review);
      assert.equal(preview.status(), 200);
      assert.equal(preview.evidence.origin, "same-origin");
      const commit = () => form.getByRole("button", { name: "Confirm model" }).click();
      assert.equal((await post("/models/confirm", commit)).status(), 303);
      await frame.getByRole("heading", {name: "classtest1", exact: true}).waitFor();
      await frame.locator('summary[aria-label="Model actions"]').press("Enter");
      const deleteForm = frame.getByRole("button", { name: "Delete model" });
      const deleted = await post("/delete", () => deleteForm.click());
      assert.equal(deleted.status(), 200);
      assert.equal((await post("/delete", () => form.getByRole("button", { name: "Confirm deletion" }).click())).status(), 303);
      await frame.getByText("No models match this view.").waitFor();
      await frame.getByRole("link", { name: "Add model" }).click();
      await form.locator('[name="manufacturer_id"]').selectOption({ label: "test · Browser fixture (-100–100)" });
      await form.locator('[name="device_class_id"]').selectOption({ label: "class · Browser class" });
      await form.locator('[name="model_number"]').fill("2");
      await form.locator('[name="display_name"]').fill("Rename fixture");
      await form.getByRole("button", { name: "Load fields" }).focus();
      assert.equal((await post("/models/preview", () =>
        form.getByRole("button", { name: "Load fields" }).press("Enter"))).status(), 200);
      await form.getByLabel("Fixture switch (required)").selectOption("0");
      assert.equal((await post("/models/preview", review)).status(), 200);
      assert.equal((await post("/models/confirm", commit)).status(), 303);
      await frame.getByRole("link", { name: "Edit model" }).click();
      await form.locator('[name="model_number"]').fill("-2");
      assert.equal((await post("/models/preview", review)).status(), 200);
      await frame.getByRole("cell", { name: "classtestn2", exact: true }).waitFor();
      assert.equal((await post("/models/confirm", commit)).status(), 303);
      await frame.getByRole("tab", {name: "History", exact: true}).press("Enter");
      await frame.locator("main li").filter({ hasText: "classtest2" }).waitFor();
      await frame.getByRole("tab", {name: "Details", exact: true}).press("Enter");
      await openSection("Settings");
      await frame.getByRole("link", { name: "Device classes", exact: true }).click();
      await frame.getByRole("link", { name: "class", exact: true }).press("Enter");
      await frame.locator(".record-header").getByText("Device Class", {exact: true}).waitFor();
      await frame.getByRole("region", {name: "Related records", exact: true}).getByRole("link", {name: "View Models"}).waitFor();
      await frame.getByRole("region", {name: "Class configuration", exact: true}).getByRole("link", {name: "Asset sequence suffix"}).click();
      await earlyPolicy("Asset sequence suffix");
      await form.getByLabel("Separator").selectOption("_");
      await form.getByLabel("Minimum digit width").fill("3");
      const suffixPost = await post("/asset-suffix", () =>
        form.getByRole("button", { name: "Review suffix" }).click());
      assert.equal(suffixPost.status(), 200);
      assert.equal(suffixPost.evidence.origin, "same-origin");
      await earlyPolicy("Confirm asset sequence suffix");
      const confirmAsset = () => form.getByRole("button", { name: "Confirm change" }).click();
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await openSection("Physical Assets", "Catalogue");
      await frame.getByRole("link", { name: "Add physical asset" }).click();
      await earlyPolicy("Add physical asset");
      await frame.getByText("Find model", {exact: true}).press("Enter");
      await frame.getByRole("searchbox", {name: "Search model", exact: true}).fill("classtestn2");
      await frame.getByRole("searchbox", {name: "Search model", exact: true}).press("Enter");
      await frame.getByText(/Proposed identifier classtestn2/).waitFor();
      await form.getByRole("textbox", { name: "Sequence", exact: true }).fill("0");
      const reviewAsset = () => form.getByRole("button", { name: "Review change" }).click();
      assert.equal((await post("/assets/preview", reviewAsset)).status(), 400);
      await frame.getByRole("alert").getByText(/Enter a sequence/).waitFor();
      await earlyPolicy("Add physical asset");
      const sequence = "9007199254740993";
      const identifier = "classtestn2_" + sequence;
      await form.getByRole("textbox", { name: "Sequence", exact: true }).fill(sequence);
      const assetPreview = await post("/assets/preview", reviewAsset);
      assert.equal(assetPreview.status(), 200);
      assert.equal(assetPreview.evidence.origin, "same-origin");
      await earlyPolicy("Confirm asset change");
      assert.equal(await frame.locator('td[data-label="Proposed identifier"]').innerText(), identifier);
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await frame.getByRole("heading", { name: identifier, exact: true }).waitFor();
      await frame.locator(".record-header").getByText("Physical Asset", {exact: true}).waitFor();
      const assetModel = frame.getByRole("region", {name: "Related records", exact: true})
        .getByRole("link", {name: "classtestn2 · Rename fixture", exact: true});
      await assetModel.press("Enter");
      await frame.locator(".record-header").getByText("Model", {exact: true}).waitFor();
      const modelAssets = frame.getByRole("region", {name: "Related records", exact: true})
        .getByRole("link", {name: "View associated Physical Assets"});
      assert.match(await modelAssets.getAttribute("href"), /model_id=[0-9a-f-]{36}/);
      await modelAssets.press("Enter");
      await frame.getByRole("link", {name: identifier, exact: true}).waitFor();

      await openSection("Settings");
      await frame.getByRole("link", { name: "Device classes", exact: true }).click();
      await frame.getByRole("link", { name: "Asset sequence suffix" }).click();
      await form.getByLabel("Minimum digit width").fill("1");
      assert.equal((await post("/asset-suffix", () =>
        form.getByRole("button", { name: "Review suffix" }).click())).status(), 200);
      await earlyPolicy("Confirm asset sequence suffix");
      await frame.getByText("1 affected physical asset.", { exact: true }).waitFor();
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await openSection("Physical Assets", "Catalogue");
      await frame.getByRole("link", { name: identifier, exact: true }).click();
      await frame.getByRole("link", { name: "Edit descriptive details" }).click();
      await earlyPolicy("Edit descriptive details");
      const editorFields = form.getByRole("group", {name: "Descriptive details"});
      const editorDocument = page.frames().find(item => item.parentFrame() === page.mainFrame());
      const gridWidth = () => editorFields.locator(".editor-fields").evaluate(element => getComputedStyle(element).gridTemplateColumns.split(" ").length);
      await editorDocument.waitForFunction(() => {
        const fields = document.querySelector(".editor-fields");
        return fields && getComputedStyle(fields).gridTemplateColumns.split(" ").length === 2;
      });
      assert.equal(await gridWidth(), 2);
      const notes = editorFields.getByLabel("Notes");
      const location = editorFields.getByLabel("Location");
      assert((await notes.boundingBox()).width > (await location.boundingBox()).width * 1.5);
      await page.setViewportSize({ width: 390, height: 850 });
      await editorDocument.waitForFunction(() => getComputedStyle(document.querySelector(".editor-fields")).gridTemplateColumns.split(" ").length === 1);
      assert.equal(await gridWidth(), 1);
      const editorActions = form.locator(".editor-actions");
      await editorActions.getByRole("link", {name: "Cancel"}).waitFor();
      await editorActions.getByRole("button", {name: "Save details"}).waitFor();
      await form.getByLabel("Location").fill("Synthetic shelf");
      assert.equal((await post("/save", () => form.getByRole("button", { name: "Save details" }).click())).status(), 303);
      await frame.getByText("Synthetic shelf", { exact: true }).waitFor();
      const assetActions = frame.locator('summary[aria-label="Asset actions"]');
      await assetActions.press("Enter");
      assert.equal(await assetActions.evaluate(element => getComputedStyle(element).listStyleType), "none");
      assert.equal(await assetActions.locator("..").locator("ul").evaluate(element => getComputedStyle(element).listStyleType), "none");
      await assetActions.press("Escape");
      assert(await assetActions.evaluate(element => element.ownerDocument.activeElement === element));
      await assetActions.press("Enter");
      await frame.getByRole("link", { name: "Retire asset", exact: true }).click();
      await earlyPolicy("Retire asset");
      assert.equal((await post("/save", () => form.getByRole("button", { name: "Confirm retirement" }).click())).status(), 303);
      await frame.locator('summary[aria-label="Asset actions"]').press("Enter");
      await frame.getByRole("link", { name: "Reactivate asset" }).click();
      await earlyPolicy("Reactivate asset");
      assert.equal((await post("/assets/preview", reviewAsset)).status(), 200);
      await earlyPolicy("Confirm asset change");
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await openSection("Settings");
      await frame.getByRole("link", { name: "Domains", exact: true }).click();
      await openReferenceEditor();
      await earlyPolicy("Domains");
      await form.getByRole("textbox", { name: /^Code/ }).fill("binary_sensor");
      await form.getByRole("textbox", { name: "Display name" }).fill("Browser Domain");
      const domainSaved = await post("/domains/save", save);
      assert.equal(domainSaved.status(), 303);
      assert.equal(domainSaved.evidence.origin, "same-origin");
      await openSection("Models", "Catalogue");
      const ownerLink = frame.locator('tbody a[href*="/models/"]:not([href$="/edit"])').filter({ hasText: "classtestn2" });
      const ownerPath = await ownerLink.getAttribute("href");
      await ownerLink.click();
      await frame.getByRole("link", { name: "Add definition", exact: true }).click();
      await earlyPolicy("Add Expected Entity Definition");
      await form.getByLabel("Name", { exact: true }).fill("Browser expected entity");
      await form.getByLabel("Domain", { exact: true }).selectOption({ label: "Browser Domain · binary_sensor" });
      const changeDefinition = () => form.getByRole("button", { name: "Review change" }).press("Enter");
      await form.getByRole("textbox", { name: "Suffix", exact: true }).fill("bad_");
      assert.equal((await post("/entity-definitions/new", changeDefinition)).status(), 409);
      await earlyPolicy("Add Expected Entity Definition");
      await frame.getByRole("alert").getByRole("link").press("Enter");
      await form.getByRole("textbox", { name: "Suffix", exact: true }).fill("_fixture");
      assert.equal((await post("/entity-definitions/new", changeDefinition)).status(), 200);
      await earlyPolicy("Confirm add for Expected Entity Definition");
      assert.equal((await post("/entity-impact/confirm", confirmAsset)).status(), 303);
      await frame.getByRole("link", { name: "Retire", exact: true }).click();
      await earlyPolicy("Retire Expected Entity Definition");
      assert.equal((await post("/retire", changeDefinition)).status(), 200);
      await earlyPolicy("Confirm retire for Expected Entity Definition");
      assert.equal((await post("/entity-impact/confirm", confirmAsset)).status(), 303);
      await frame.getByRole("link", { name: "Restore", exact: true }).click();
      await earlyPolicy("Restore Expected Entity Definition");
      assert.equal((await post("/restore", changeDefinition)).status(), 200);
      assert.equal((await post("/entity-impact/confirm", confirmAsset)).status(), 303);
      await frame.getByRole("link", { name: "View generated entities", exact: true }).click();
      const expected = "binary_sensor." + identifier + "__fixture";
      await frame.getByRole("link", { name: expected, exact: true }).click();
      await frame.getByRole("tab", {name: "History", exact: true}).press("Enter");
      await frame.getByRole("heading", { name: "Identifier and lifecycle history" }).waitFor();
      await frame.getByRole("tab", {name: "Details", exact: true}).press("Enter");
      assert.equal(await frame.locator('form[method="post"]').count(), 0);
      const settings = () => openSection("Settings");
      const setReference = async (label, key, code, display) => {
        await settings();
        await frame.getByRole("link", { name: label, exact: true }).click();
        await openReferenceEditor();
        await earlyPolicy(label);
        await form.getByRole("textbox", { name: /^Code/ }).fill(code);
        await form.getByRole("textbox", { name: "Display name" }).fill(display);
        const result = await post(`/${key}/save`, save);
        assert.equal(result.status(), 303);
        assert.equal(result.evidence.origin, "same-origin");
      };
      await setReference("Group classes", "group_classes", "gr", "Browser Group class");
      await setReference("Controllers", "controllers", "ct", "Browser controller");
      await openSection("Groups", "Catalogue");
      await frame.getByRole("link", { name: "Add Group", exact: true }).click();
      await earlyPolicy("Add Group");
      await form.getByLabel("Group class", { exact: true }).selectOption({ label: "Browser Group class · gr" });
      await form.getByLabel("Controller", { exact: true }).selectOption({ label: "Browser controller · ct" });
      await form.getByLabel("Domain", { exact: true }).selectOption({ label: "Browser Domain · binary_sensor" });
      await form.getByLabel("Display name", { exact: true }).fill("Browser Group");
      await form.getByLabel("Technical ID", { exact: true }).fill("bad_");
      const reviewGroup = () => form.getByRole("button", { name: "Review change", exact: true }).click();
      assert.equal((await post("/groups/new", reviewGroup)).status(), 409);
      await earlyPolicy("Add Group");
      await frame.getByRole("alert").getByRole("link").press("Enter");
      await form.getByLabel("Technical ID", { exact: true }).fill("fixture");
      const groupPreview = await post("/groups/new", reviewGroup);
      assert.equal(groupPreview.status(), 200);
      assert.equal(groupPreview.evidence.origin, "same-origin");
      await earlyPolicy("Confirm add Group");
      const confirmGroup = () => post("/group-impact/confirm", confirmAsset);
      assert.equal((await confirmGroup()).status(), 303);
      await frame.getByRole("link", { name: "Edit direct members", exact: true }).click();
      await earlyPolicy("Edit direct members");
      const member = form.getByRole("checkbox", { name: new RegExp(identifier) });
      await member.check();
      const memberSearch = form.getByRole("textbox", { name: "Search choices" });
      const filterMembers = () => post("/membership", () =>
        form.getByRole("button", { name: "Filter choices", exact: true }).click());
      await memberSearch.fill("no fixture matches");
      assert.equal((await filterMembers()).status(), 200);
      await earlyPolicy("Edit direct members");
      await form.getByText("1 selected outside these filters", { exact: true }).waitFor();
      await memberSearch.fill(identifier);
      assert.equal((await filterMembers()).status(), 200);
      assert.equal(await member.isChecked(), true);
      const reviewMembers = () => form.getByRole("button", { name: "Review memberships" }).click();
      assert.equal((await post("/membership", reviewMembers)).status(), 200);
      await earlyPolicy("Confirm direct memberships");
      assert.equal((await confirmGroup()).status(), 303);
      for (const [action, label] of [["retire", "Retire"], ["reactivate", "Reactivate"]]) {
        await frame.locator('summary[aria-label="Group actions"]').press("Enter");
        await frame.getByRole("link", { name: `${label} Group`, exact: true }).click();
        await earlyPolicy(`${label} Group`);
        assert.equal((await post(`/${action}`, reviewGroup)).status(), 200);
        await earlyPolicy(`Confirm ${label.toLowerCase()} Group`);
        assert.equal((await confirmGroup()).status(), 303);
      }
      await frame.getByRole("link", { name: "Edit direct members", exact: true }).click();
      await member.uncheck();
      await memberSearch.fill("no fixture matches");
      assert.equal((await filterMembers()).status(), 200);
      await memberSearch.fill(identifier);
      assert.equal((await filterMembers()).status(), 200);
      assert.equal(await member.isChecked(), false);
      assert.equal((await post("/membership", reviewMembers)).status(), 200);
      assert.equal((await confirmGroup()).status(), 303);
      await frame.getByRole("link", { name: "Edit Group", exact: true }).click();
      await earlyPolicy("Edit Group");
      await form.getByLabel("Display name", { exact: true }).fill("Changed Browser Group");
      assert.equal((await post("/edit", () => form.getByRole("button", { name: "Save or review changes" }).click())).status(), 303);
      await frame.locator('summary[aria-label="Group actions"]').press("Enter");
      await frame.getByRole("link", { name: "Delete Group", exact: true }).click();
      await earlyPolicy("Delete Group");
      assert.equal((await post("/delete", reviewGroup)).status(), 200);
      await earlyPolicy("Confirm delete Group");
      assert.equal((await confirmGroup()).status(), 303);
      const home = () => openSection("Observation", "Home Assistant");
      const refreshHA = () => post("/home-assistant/refresh", () =>
        frame.getByRole("button", {name: "Refresh from Home Assistant"}).click());
      const waitForHA = async text => {
        for (let attempt = 0; attempt < 20; attempt += 1) {
          if (await frame.getByText(text).count()) return;
          await home();
        }
        await frame.getByText(text).waitFor();
      };
      await home();
      await earlyPolicy("Home Assistant");
      await frame.getByText("No successful observation", {exact: false}).waitFor();
      assert.equal((await refreshHA()).status(), 303);
      await waitForHA(/Last successful observation/);
      await openSection("Overview");
      await earlyPolicy("Overview");
      const observationCards = frame.getByRole("region", {name: "Home Assistant", exact: true});
      await observationCards.getByText("Last successful observation", {exact: false}).waitFor();
      const observedAt = observationCards.locator("time[datetime][data-local-time]");
      assert.match(await observedAt.getAttribute("datetime"), /^20\d\d-/);
      assert.doesNotMatch(await observedAt.innerText(), /T\d\d:\d\d:/);
      await observationCards.locator(".time-age").waitFor();
      await observationCards.getByRole("link", {name: "7 present devices across all scopes"}).press("Enter");
      await frame.getByRole("heading", {name: "HA Devices", exact: true}).waitFor();
      await frame.getByRole("link", {name: "Child", exact: true}).waitFor();
      await frame.getByRole("link", {name: "Parent", exact: true}).waitFor();
      // The Present view includes eligible observations before their integration is in catalogue scope.
      await openSection("HA Entities", "Home Assistant");
      await frame.getByRole("row").filter({hasText: "light.room"})
        .getByRole("link", {name: "Shared name", exact: true}).press("Enter");
      await frame.getByRole("heading", {name: "Observed Group membership"}).waitFor();
      await frame.getByText("HA-reported Entity membership · Hue · state entity id", {exact: true}).waitFor();
      await frame.getByText("The list can omit resources without Home Assistant Entity mappings.").waitFor();
      await openSection("HA Integrations", "Home Assistant");
      await frame.getByRole("checkbox", {name: "Select Bridge", exact: true}).check();
      assert.equal((await post("/integrations/scope", () =>
        frame.getByRole("button", {name: "Review selected changes"}).click())).status(), 200);
      await earlyPolicy("Review scope changes");
      assert.equal((await post("/integrations/scope/confirm", () =>
        frame.getByRole("button", {name: "Confirm scope change"}).click())).status(), 303);
      await openSection("Bulk Association", "Home Assistant");
      await earlyPolicy("Bulk Association");
      const bulk = name => post("/home-assistant/bulk-association", () =>
        frame.getByRole("button", {name, exact: true}).click());
      assert.equal((await bulk("Suggest exact matches")).status(), 200);
      await frame.getByRole("heading", {name: "Exact Entity matches"}).waitFor();
      assert.equal((await bulk("Add manual pair")).status(), 200);
      await frame.getByLabel("Expected record type").selectOption("asset");
      assert.equal((await bulk("Change record type")).status(), 200);
      assert.equal((await bulk("Choose " + identifier)).status(), 200);
      const chooseParent = frame.getByRole("row").filter({hasText: "Parent"})
        .getByRole("button", {name: /^Choose /});
      assert.equal((await post("/home-assistant/bulk-association", () => chooseParent.click())).status(), 200);
      assert.equal((await bulk("Add to selection")).status(), 200);
      await frame.getByText("0 Entity pairs · 1 Device pairs", {exact: true}).waitFor();
      assert.equal((await bulk("Review batch")).status(), 200);
      await earlyPolicy("Review bulk associations");
      await frame.getByRole("button", {name: "Confirm 1 new associations", exact: true}).waitFor();
      assert.equal((await bulk("Edit selection")).status(), 200);
      await frame.getByText("0 Entity pairs · 1 Device pairs", {exact: true}).waitFor();
      assert.equal((await bulk("Review batch")).status(), 200);
      await frame.locator('input[name="preview"]').evaluate(input => { input.value += "!"; });
      assert.equal((await post("/home-assistant/bulk-association/confirm", () =>
        frame.getByRole("button", {name: "Confirm 1 new associations", exact: true}).click())).status(), 400);
      const bulkError = frame.getByRole("alert").filter({hasText: "Open a new bulk review"});
      await bulkError.waitFor();
      assert(await bulkError.evaluate(element => element.ownerDocument.activeElement === element));
      assert.match(page.frames().find(item => item.parentFrame() === page.mainFrame()).url(),
                   /\/api\/hassio_ingress\/fixture\/home-assistant\/bulk-association\/confirm$/);
      await home();
      assert.equal((await refreshHA()).status(), 303);
      await waitForHA(/Stale observation/);
      await openSection("HA Devices", "Home Assistant");
      await frame.getByRole("heading", {name: "HA Devices", exact: true}).waitFor();
      await frame.getByText("Filters", {exact: true}).press("Enter");
      await frame.getByRole("combobox", {name: "View", exact: true}).selectOption("discovery");
      await frame.getByRole("button", {name: "Apply filters", exact: true}).click();
      await frame.getByRole("link", {name: "Child", exact: true}).click();
      const expectedOption = frame.getByRole("option", {name: new RegExp("^" + identifier + " ")});
      await frame.getByRole("combobox", {name: "Expected record", exact: true}).selectOption(await expectedOption.getAttribute("value"));
      assert.equal((await post("/association", () =>
        frame.getByRole("button", {name: "Review association", exact: true}).click())).status(), 200);
      await earlyPolicy("Review association");
      await frame.getByText(/This observation is stale/).waitFor();
      assert.equal((await post("/association/confirm", () =>
        frame.getByRole("button", {name: "Confirm create", exact: true}).click())).status(), 303);
      await frame.getByRole("link", {name: identifier, exact: true}).click();
      await frame.getByRole("heading", {name: "Home Assistant associations"}).waitFor();
      await frame.getByRole("link", {name: "Reconciliation findings for this Asset"}).click();
      await earlyPolicy("Reconciliation");
      const locationFinding = frame.getByRole("row").filter({ hasText: "Synthetic shelf" });
      await locationFinding.locator('summary[aria-label="Finding actions"]').press("Enter");
      assert.equal((await post("/reconciliation/preview", () =>
        locationFinding.getByRole("button", {name: "Review acceptance"}).press("Enter"))).status(), 200);
      await earlyPolicy("Confirm acceptance");
      await frame.getByRole("checkbox", {name: /reviewed the stale observation/}).check();
      await frame.getByRole("textbox", {name: "Private note (optional)"}).fill("Intentional browser fixture");
      assert.equal((await post("/reconciliation/confirm", () =>
        frame.getByRole("button", {name: "Accept difference"}).click())).status(), 303);
      await frame.getByText("Intentional browser fixture", {exact: false}).waitFor();

      await openSection("HA Devices", "Home Assistant");
      await frame.getByRole("checkbox", {name: "Select Child", exact: true}).check();
      assert.equal((await post("/devices/scope", () =>
        frame.getByRole("button", {name: "Review selected changes"}).click())).status(), 200);
      assert.equal((await post("/devices/scope/confirm", () =>
        frame.getByRole("button", {name: "Confirm scope change"}).click())).status(), 303);
      await openSection("Reconciliation");
      await earlyPolicy("Reconciliation");
      await frame.getByText("Filters", {exact: true}).press("Enter");
      await frame.locator('select[name="status"]').selectOption("suspended");
      await frame.getByRole("button", {name: "Apply filters", exact: true}).click();
      await frame.getByText("Prior accepted expected value", {exact: false}).waitFor();
      assert.equal(await frame.locator(".applied-criteria").innerText(), "Applied filters: Status: Suspended");
      const suspended = frame.getByRole("row").filter({hasText: "Prior accepted expected value"});
      await suspended.locator('summary[aria-label="Finding actions"]').press("Enter");
      assert.equal((await post("/reconciliation/preview", () =>
        suspended.getByRole("button", {name: "Review withdrawal"}).press("Enter"))).status(), 200);
      await earlyPolicy("Confirm withdrawal");
      await frame.getByText("Prior accepted observed value", {exact: true}).waitFor();
      await frame.getByText("Landing", {exact: true}).waitFor();
      assert.equal((await post("/reconciliation/confirm", () =>
        frame.getByRole("button", {name: "Withdraw acceptance"}).click())).status(), 303);
      await frame.getByText("Acceptance withdrawn.", {exact: true}).waitFor();
      await openSection("HA Devices", "Home Assistant");
      await frame.getByRole("link", {name: "Child", exact: true}).click();
      assert.equal((await post("/association", () =>
        frame.getByRole("button", {name: "Review disassociation", exact: true}).click())).status(), 200);
      assert.equal((await post("/association/confirm", () =>
        frame.getByRole("button", {name: "Confirm remove", exact: true}).click())).status(), 303);
      await frame.getByText("Association updated.", {exact: true}).waitFor();
      await page.setViewportSize({width: 440, height: 800});
      await navToggle.waitFor();
      await home();
      await frame.locator('summary[aria-label="Observation actions"]').press("Enter");
      await frame.getByRole("link", {name: "Review a Home Assistant continuity break"}).focus();
      await page.keyboard.press("Enter");
      await earlyPolicy("Review continuity break");
      assert.equal((await post("/continuity", () =>
        frame.getByRole("button", {name: "Confirm continuity break"}).click())).status(), 303);
      await frame.getByText("Home Assistant continuity break recorded.").waitFor();
      // Wait for navigation's media-query handler as well as the CSS viewport change.
      const desktopNavigation = await navToggle.evaluateHandle(toggle => {
        const media = toggle.ownerDocument.defaultView.matchMedia("(max-width: 42rem)");
        return {ready: media.matches
          ? new Promise(resolve => media.addEventListener("change", () => resolve(), {once: true}))
          : Promise.resolve()};
      });
      try {
        await page.setViewportSize({width: 1280, height: 720});
        await desktopNavigation.evaluate(({ready}) => ready);
      } finally {
        await desktopNavigation.dispose();
      }
      await navToggle.waitFor({ state: "hidden" });
      await openSection("Expected Entities", "Catalogue");
      await frame.getByRole("link", { name: expected, exact: true }).press("Enter");
      await frame.locator(".record-header").getByText("Expected Entity", {exact: true}).waitFor();
      await frame.getByRole("region", {name: "Related records", exact: true})
        .getByRole("link", {name: identifier, exact: true}).press("Enter");
      await frame.locator(".record-header").getByText("Physical Asset", {exact: true}).waitFor();
      await frame.locator('summary[aria-label="Asset actions"]').press("Enter");
      await frame.getByRole("link", { name: "Retire asset", exact: true }).click();
      assert.equal((await post("/save", () => form.getByRole("button", { name: "Confirm retirement" }).click())).status(), 200);
      await earlyPolicy("Confirm asset change");
      await frame.getByRole("heading", { name: "Expected Entity impact" }).waitFor();
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await frame.locator('summary[aria-label="Asset actions"]').press("Enter");
      await frame.getByRole("link", { name: "Reactivate asset" }).click();
      assert.equal((await post("/assets/preview", reviewAsset)).status(), 200);
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await frame.locator('summary[aria-label="Asset actions"]').press("Enter");
      await frame.getByRole("link", { name: "Delete asset" }).click();
      await earlyPolicy("Delete asset");
      assert.equal((await post("/save", () => form.getByRole("button", { name: "Confirm deletion" }).click())).status(), 200);
      await earlyPolicy("Confirm asset change");
      assert.equal((await post("/assets/confirm", confirmAsset)).status(), 303);
      await frame.getByText("No physical assets match these filters.").waitFor();
      await openSection("Settings");
      await frame.getByRole("link", { name: "Excel interchange", exact: true }).click();
      await earlyPolicy("Excel interchange");
      await frame.getByLabel("Catalogue workbook").setInputFiles(catalogueFixture());
      assert.equal((await post("/excel/upload", () =>
        frame.getByRole("button", { name: "Upload for review" }).click())).status(), 303);
      await frame.getByRole("heading", { name: "Upload review" }).waitFor();
      assert.equal((await post("/excel/confirm", () =>
        frame.getByRole("button", { name: "Confirm import", exact: true }).click())).status(), 303);
      await frame.getByRole("heading", { name: "Import committed" }).waitFor();
      await frame.getByText("Fixture.xlsx", {exact: false}).waitFor();
      return `Origin ${originClass}; Settings, Domains, Models, Definitions, Physical Assets, Groups, membership, observed refresh, scoping, stale association, reconciliation acceptance and withdrawal, continuity, Bulk Association, and Excel import passed`;
    }
    return `Origin ${originClass}; Secure cookie sent; CRUD and cleanup passed`;
  } finally {
    if (context) await context.close();
    lines.close();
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
      if (process.env.ASTV_BASELINE !== "1") {
        console.log(`${name} HTTPS bulk pages: ${await exercise(browser, "core-policy", "https", lanHost || "127.0.0.1", "bulk")}`);
        console.log(`${name} HTTPS staged inspection: ${await exercise(browser, "core-policy", "https", lanHost || "127.0.0.1", "staged")}`);
        console.log(`${name} HTTPS migration: ${await exercise(browser, "core-policy", "https", lanHost || "127.0.0.1", "migration")}`);
      }
    } finally {
      await browser.close();
    }
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
