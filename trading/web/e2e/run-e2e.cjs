/* Browser end-to-end test of the critical workflows against a running JARVIS server.
 *   node e2e/run-e2e.cjs http://127.0.0.1:8000 <admin-username> <admin-password> [screenshot-dir]
 * Uses the system Playwright (require('playwright')). Exits non-zero on any failed step. */
const { chromium, devices } = require("playwright");

const [base, user, pass, shots] = process.argv.slice(2);
const steps = [];
const fail = (msg) => { throw new Error(msg); };

async function step(name, fn) {
  const t0 = Date.now();
  try { await fn(); steps.push({ name, ok: true, ms: Date.now() - t0 }); }
  catch (e) { steps.push({ name, ok: false, error: e.message.split("\n")[0] }); throw e; }
}

(async () => {
  const browser = await chromium.launch();
  // E2E_IGNORE_HTTPS=1 for staging behind a self-signed certificate (e.g. Caddy `tls internal`)
  const tlsOpts = process.env.E2E_IGNORE_HTTPS ? { ignoreHTTPSErrors: true } : {};
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, ...tlsOpts });
  const page = await ctx.newPage();
  const consoleErrors = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push("pageerror: " + e.message));
  let ok = true;
  try {
    await step("wrong password is rejected", async () => {
      await page.goto(base + "/");
      await page.waitForURL(/\/login/);
      await page.fill('input[autocomplete="username"]', user);
      await page.fill('input[type="password"]', "definitely-not-it");
      await page.click('button:has-text("Sign in")');
      await page.getByText("invalid username or password").waitFor({ timeout: 10000 });
    });
    await step("login and live command center", async () => {
      await page.fill('input[type="password"]', pass);
      await page.click('button:has-text("Sign in")');
      await page.waitForURL(base + "/");
      await page.getByRole("heading", { name: "Command Center" }).waitFor();
      await page.waitForFunction(() => document.body.innerText.includes("$100,000") || /\$\d{2,3},\d{3}\.\d\d/.test(document.body.innerText), null, { timeout: 20000 });
      await page.locator("svg text", { hasText: "ORCH" }).first().waitFor();
      await page.waitForFunction(() => /BTC-USD[\s\S]{0,80}\d{2},\d{3}\.\d\d/.test(document.body.innerText), null, { timeout: 30000 });
      if (shots) await page.screenshot({ path: shots + "/e2e-command.png" });
    });
    await step("agents page lists 15 agents and opens a profile", async () => {
      await page.click('nav >> text=Agents');
      await page.getByText("Master Orchestrator Agent").first().waitFor();
      const cards = await page.locator('a[href^="/agents/"]').count();
      if (cards < 15) fail(`only ${cards} agent cards`);
      await page.click('a[href="/agents/risk"]');
      await page.getByText("Responsibilities").waitFor();
      await page.getByText("Risk Management Agent").first().waitFor();
    });
    await step("voice assistant answers from live data", async () => {
      await page.goto(base + "/voice");
      await page.locator("h2", { hasText: "Conversation" }).first().waitFor();
      await page.waitForTimeout(800);   // let stored history load
      const before = (await page.innerText("main")).match(/Bitcoin is [\d,]+\.\d\d/g)?.length ?? 0;
      await page.fill('input[placeholder^="Ask JARVIS"]', "what is the price of bitcoin");
      await page.click('button[aria-label="Send"]');
      await page.waitForFunction((n) => (document.body.innerText.match(/Bitcoin is [\d,]+\.\d\d/g) || []).length > n, before, { timeout: 15000 });
    });
    await step("emergency stop engage and password-protected release", async () => {
      await page.click('button[aria-label="Emergency stop"]');
      await page.click('button:has-text("Engage emergency stop")');
      await page.getByText(/Emergency stop engaged —/).waitFor({ timeout: 10000 });
      await page.click('button[aria-label="Emergency stop"]');
      await page.fill('input[autocomplete="current-password"]', pass);
      await page.click('button:has-text("Release emergency stop")');
      await page.getByText(/Emergency stop engaged —/).waitFor({ state: "detached", timeout: 10000 });
    });
    await step("settings change is applied live", async () => {
      await page.goto(base + "/settings");
      const sel = page.locator("label", { hasText: "Trading mode" }).locator("select");
      const target = (await sel.inputValue()) === "supervised" ? "hybrid" : "supervised";
      await sel.selectOption(target);
      await page.click('button:has-text("Save")');
      await page.getByText("Saved: mode").waitFor();
      await page.getByText(`mode: ${target}`).waitFor({ timeout: 10000 });
    });
    await step("manual paper order through the risk engine, edit its stop and target, then close", async () => {
      // A symbol closed at a loss in the last 30 min is (correctly) blocked by the loss-cooldown check, so a re-run
      // tries the next instrument. Any other rejection fails the test.
      let traded = null;
      for (const sym of ["ETH-USD", "SOL-USD", "LTC-USD", "LINK-USD", "AVAX-USD", "BTC-USD"]) {
        await page.goto(base + "/markets/" + sym);
        await page.click('button:has-text("Order")');
        const live = await page.waitForFunction(() => {
          const m = document.body.innerText.match(/Live price\s*\n?\s*([\d,]+\.\d+)/);
          return m ? parseFloat(m[1].replace(/,/g, "")) : null;
        }, null, { timeout: 20000 });
        const px = await live.jsonValue();
        const qtyVal = (1000 / px).toPrecision(4);
        await page.locator("label", { hasText: "Quantity" }).locator("input").fill(qtyVal);
        await page.locator("label", { hasText: "Stop-loss" }).locator("input").fill((px * 0.97).toPrecision(8));
        await page.locator("label", { hasText: "Take-profit" }).locator("input").fill((px * 1.06).toPrecision(8));
        await page.click('button:has-text("Place paper buy order")');
        const outcome = await Promise.race([
          page.getByText(new RegExp("filled buy .* " + sym)).waitFor({ timeout: 15000 }).then(() => "filled"),
          page.getByText(/risk check failed/).waitFor({ timeout: 15000 }).then(async () => await page.getByText(/risk check failed/).innerText()),
        ]);
        if (outcome === "filled") { traded = sym; break; }
        if (!/loss_cooldown/.test(outcome)) fail("unexpected rejection: " + outcome);
      }
      if (!traded) fail("every candidate instrument was in loss cooldown");
      await page.goto(base + "/portfolio");
      await page.locator("td", { hasText: traded }).first().waitFor();
      // move the stop up and remove the target with the position editor; check the server state
      await page.click(`button[aria-label="Edit stop and target for ${traded}"]`);
      const slInput = page.locator('input[aria-label="Stop-loss price"]');
      const newSl = parseFloat((parseFloat(await slInput.inputValue()) * 1.005).toPrecision(8));
      await slInput.fill(String(newSl));
      await page.fill('input[aria-label="Take-profit price"]', "");
      await page.click('form button:has-text("Save")');
      await slInput.waitFor({ state: "detached", timeout: 10000 });
      const pos = await page.evaluate(async (s) => (await (await fetch("/api/portfolio")).json()).positions.find((x) => x.symbol === s), traded);
      if (!pos || Math.abs(pos.stop_loss - newSl) > newSl * 1e-6 || pos.take_profit !== null) fail("protection edit not applied: " + JSON.stringify(pos));
      page.once("dialog", (d) => d.accept());
      await page.click('button:has-text("Close")');
      await page.getByText("No open positions").waitFor({ timeout: 15000 });
      await page.goto(base + "/history?tab=trades");
      await page.locator("td", { hasText: traded }).first().waitFor();
    });
    await step("audit chain verifies in the UI", async () => {
      await page.goto(base + "/system");
      await page.click('button:has-text("Audit log")');
      await page.click('button:has-text("Verify chain")');
      await page.getByText(/Chain intact: \d+ entries verified/).waitFor();
    });
    await step("mobile layout: bottom navigation and voice dock", async () => {
      const m = await browser.newContext({ ...devices["Pixel 7"], ...tlsOpts });
      await m.addCookies(await ctx.cookies());
      const mp = await m.newPage();
      await mp.goto(base + "/");
      await mp.locator("nav >> text=Markets").last().waitFor();
      await mp.click('button[aria-label="Open voice assistant"]');
      await mp.getByText("JARVIS assistant").waitFor();
      if (shots) await mp.screenshot({ path: shots + "/e2e-mobile.png" });
      const overflow = await mp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      if (overflow) fail("horizontal overflow on mobile");
      await m.close();
    });
    // With a self-signed staging certificate Chromium refuses to fetch the service-worker script (even with
    // ignoreHTTPSErrors); that cannot happen with a real certificate, so it is only exempted in that mode.
    const unexpected = consoleErrors.filter((e) => !/401|status of 4\d\d/.test(e) &&
      !(process.env.E2E_IGNORE_HTTPS && /SSL certificate error occurred when fetching the script/.test(e)));
    await step("no unexpected console errors or CSP violations", async () => {
      if (unexpected.length) fail(unexpected.join(" | "));
    });
  } catch (e) {
    ok = false;
  } finally {
    await browser.close();
    console.log(JSON.stringify({ ok, steps }, null, 1));
    process.exit(ok ? 0 : 1);
  }
})();
