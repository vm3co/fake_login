import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, readFile } from "node:fs/promises";
import { isIP } from "node:net";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.DPT_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.DPT_REPORT_ACCEPTANCE_URL;
const address = new URL(base);
assert.equal(address.protocol, "http:");
assert.equal(address.port, "8080");
assert.ok(isIP(address.hostname) && address.hostname.startsWith("10."));
const output = "/tmp/dpt010-acceptance/browser";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true });
try {
  for (const username of ["customer-a", "internal@example.invalid"]) {
    const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, acceptDownloads: true });
    await context.route("**/*", route => new URL(route.request().url()).origin === address.origin ? route.continue() : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    await page.goto(base + "/session/signin", { waitUntil: "domcontentloaded" });
    await page.getByRole("textbox", { name: "Username", exact: true }).fill(username);
    await page.getByRole("textbox", { name: "Password", exact: true }).fill("synthetic-report-password");
    const authenticated = page.waitForResponse(response => response.url().endsWith("/api/auth/login"));
    await page.getByRole("button", { name: "Login", exact: true }).click();
    const login = await (await authenticated).json();
    assert.equal(login.status, "success");
    assert.equal(login.accessToken.split(".").length, 3);
    const customer = username === "customer-a";
    await page.waitForURL(url => url.pathname === (customer ? "/customer" : "/dashboard/default"));
    await page.goto(base + (customer ? "/customer/report-presentations" : "/report-presentations"), { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "報告轉簡報", exact: true }).waitFor();
    const fixture = await context.request.get(base + "/__fixtures__/normal.docx");
    assert.equal(fixture.status(), 200);
    await page.locator("input[type=file]").setInputFiles({ name: "acceptance.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: await fixture.body() });
    await page.getByRole("button", { name: "上傳並轉換", exact: true }).click();
    const download = page.getByRole("button", { name: "下載 PPTX", exact: true });
    await download.waitFor({ timeout: 45000 });
    const saving = page.waitForEvent("download");
    await download.click();
    const saved = await saving;
    assert.equal(saved.suggestedFilename(), "acceptance.pptx");
    const name = customer ? "customer" : "internal";
    await saved.saveAs(output + "/" + name + ".pptx");
    assert.deepEqual([...(await readFile(output + "/" + name + ".pptx")).subarray(0, 4)], [80, 75, 3, 4]);
    await page.mouse.move(1000, 750);
    await page.screenshot({ path: output + "/" + name + "-desktop.png", fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    if (!customer) {
      await page.waitForFunction(() => {
        const heading = document.querySelector('h6[title="社交工程管理系統"]');
        return heading && heading.getBoundingClientRect().height < 40 && heading.getBoundingClientRect().bottom < 65;
      });
      const title = await page.getByRole("heading", { name: "社交工程管理系統", exact: true }).boundingBox();
      const content = await page.getByRole("heading", { name: "報告轉簡報", exact: true }).boundingBox();
      assert.ok(title.y + title.height < content.y);
      const account = await page.getByTitle(username, { exact: true }).boundingBox();
      assert.ok(account.x >= 0 && account.x + account.width <= 390);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: output + "/" + name + "-mobile.png", fullPage: true });
    console.log("PASS real login/JWT/Nginx/browser upload/download", name);
    await context.close();
  }
} finally {
  await browser.close();
}