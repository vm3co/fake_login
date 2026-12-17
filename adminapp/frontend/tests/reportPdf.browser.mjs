import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, readFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.DPT_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.DPT_PDF_UI_URL || "http://127.0.0.1:15174";
const address = new URL(base);
assert.ok(base === "http://127.0.0.1:15174" || (address.protocol === "http:" && address.hostname.startsWith("10.") && address.port === "8080"));
const clean = process.env.DPT_PDF_CLEAN_IMAGE === "true";
const output = clean ? "/tmp/dpt013-clean-browser" : "/tmp/dpt013-browser";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 1000 }, acceptDownloads: true });
  const external = [];
  await context.route("**/*", route => {
    if (new URL(route.request().url()).origin === base) return route.continue();
    external.push(route.request().url());
    return route.abort();
  });
  if (clean) await context.route("**/api/get_sendtasks", route => route.fulfill({ json: { status: "success", data: [] } }));
  await context.addInitScript(origin => {
    if (location.origin === origin) localStorage.setItem("accessToken", "fixture." + btoa(JSON.stringify({ username: "customer-a", exp: Math.floor(Date.now() / 1000) + 3600 })) + ".fixture");
  }, base);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(25000);
  const route = clean ? "/report-presentations" : "/customer/report-presentations";
  await page.goto(base + route);
  await page.getByRole("heading", { name: "報告轉簡報", exact: true }).waitFor();
  const original = clean ? await readFile("/tmp/dpt010-acceptance/final-artifacts/normal.docx") : await (await context.request.get(base + "/__fixtures__/normal.docx")).body();
  await page.locator("input[type=file]").setInputFiles({ name: "內網測試.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: original });
  const uploaded = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/api/report-presentations"));
  await page.getByRole("button", { name: "上傳並轉換", exact: true }).click();
  const job = (await (await uploaded).json()).job_id;
  const token = await page.evaluate(() => localStorage.getItem("accessToken"));
  const headers = { Authorization: "Bearer " + token };
  await page.goto("about:blank");
  let final;
  const deadline = Date.now() + 240000;
  while (Date.now() < deadline) {
    final = await (await context.request.get(base + "/api/report-presentations/" + job, { headers })).json();
    if (final.pdf_exports?.source?.state === "ready" && final.pdf_exports?.presentation?.state === "ready") break;
    assert.ok(!Object.values(final.pdf_exports || {}).some(value => value.state === "failed"), JSON.stringify(final));
    await page.waitForTimeout(500);
  }
  assert.equal(final.pdf_exports.source.state, "ready");
  assert.equal(final.pdf_exports.presentation.state, "ready");
  assert.equal(final.pdf_exports.presentation.pages, 29);
  const identity = clean ? '["user","synthetic-clean-owner"]' : '["customer","customer-a"]';
  await context.addInitScript(({ key, identifier, origin }) => {
    if (location.origin === origin) sessionStorage.setItem("report-presentations:" + key, JSON.stringify([identifier]));
  }, { key: identity, identifier: job, origin: base });
  await page.goto(base + route);
  const canvas = page.getByLabel("簡報 PDF 預覽", { exact: true });
  await canvas.waitFor();
  async function nonblank(target) {
    await target.evaluate(element => new Promise((resolve, reject) => {
      const started = Date.now();
      function check() {
        const data = element.getContext("2d").getImageData(0, 0, element.width, element.height).data;
        let dark = 0;
        for (let index = 0; index < data.length; index += 16) if (data[index + 3] && data[index] + data[index + 1] + data[index + 2] < 650) dark += 1;
        if (dark > 100) resolve();
        else if (Date.now() - started > 15000) reject(new Error("Preview canvas blank"));
        else requestAnimationFrame(check);
      }
      check();
    }));
  }
  await nonblank(canvas);
  await page.getByRole("button", { name: "下一頁", exact: true }).click();
  assert.equal(await page.getByRole("spinbutton", { name: "預覽頁碼", exact: true }).inputValue(), "2");
  await nonblank(canvas);
  await page.getByRole("button", { name: "放大", exact: true }).click();
  await page.getByRole("button", { name: "符合寬度", exact: true }).click();
  await page.getByRole("button", { name: "全螢幕預覽", exact: true }).click();
  await page.waitForFunction(() => document.fullscreenElement !== null);
  await page.evaluate(() => document.exitFullscreen());
  await page.waitForFunction(() => document.fullscreenElement === null);
  for (const [tab, button, expected] of [["簡報 PPTX", "下載簡報 PDF", "內網測試_ppt.pdf"], ["原始 DOCX", "下載原文件 PDF", "內網測試_doc.pdf"]]) {
    await page.getByRole("tab", { name: tab, exact: true }).click();
    await page.getByRole("button", { name: button, exact: true }).waitFor();
    const saving = page.waitForEvent("download");
    await page.getByRole("button", { name: button, exact: true }).click();
    const saved = await saving;
    assert.equal(saved.suggestedFilename(), expected);
    const destination = output + "/" + (tab === "簡報 PPTX" ? "presentation.pdf" : "source.pdf");
    await saved.saveAs(destination);
    assert.ok((await readFile(destination)).subarray(0, 5).toString() === "%PDF-");
  }
  const sourceCanvas = page.getByLabel("原文件 PDF 預覽", { exact: true });
  await sourceCanvas.waitFor();
  await nonblank(sourceCanvas);
  await page.screenshot({ path: output + "/source-desktop.png", fullPage: true, animations: "disabled" });
  await page.getByRole("tab", { name: "簡報 PPTX", exact: true }).click();
  await canvas.waitFor();
  await nonblank(canvas);
  await page.screenshot({ path: output + "/presentation-desktop.png", fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
  await nonblank(canvas);
  await page.getByRole("region", { name: "文件預覽", exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: output + "/presentation-mobile.png", fullPage: true, animations: "disabled" });
  await page.screenshot({ path: output + "/presentation-mobile-viewport.png", animations: "disabled" });
  assert.deepEqual(external, []);
  assert.deepEqual(errors, []);
  console.log("PASS automatic both PDFs before preview action, authenticated downloads, nonblank source/presentation canvas, pagination/zoom/fullscreen, desktop/mobile, no external requests", JSON.stringify(final.pdf_exports));
  await context.close();
} finally {
  await browser.close();
}