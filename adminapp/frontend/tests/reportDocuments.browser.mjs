import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.DPT_PLAYWRIGHT_MODULE || "playwright");
const base = "http://127.0.0.1:15174";
const output = "/tmp/dpt-documents-browser";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, acceptDownloads: true });
  await context.route("**/*", route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  await context.addInitScript(() => {
    localStorage.setItem("accessToken", "fixture." + btoa(JSON.stringify({ username: "customer-a", exp: Math.floor(Date.now() / 1000) + 3600 })) + ".fixture");
  });
  const page = await context.newPage();
  page.setDefaultTimeout(20000);
  await page.goto(base + "/customer/report-presentations");
  await page.getByRole("heading", { name: "報告轉簡報", exact: true }).waitFor();
  const response = await context.request.get(base + "/__fixtures__/normal.docx");
  assert.equal(response.status(), 200);
  const original = await response.body();
  const name = "年度 客戶報告.docx";
  await page.locator("input[type=file]").setInputFiles({ name, mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: original });
  await page.getByRole("button", { name: "上傳並轉換", exact: true }).click();
  const pptx = page.getByRole("button", { name: "下載 PPTX", exact: true });
  await pptx.waitFor({ timeout: 45000 });
  const selector = page.getByRole("combobox", { name: "工作", exact: true });
  assert.equal(await selector.innerText(), name);
  const input = page.getByRole("textbox", { name: "工作名稱", exact: true });
  assert.equal(await input.inputValue(), name);
  const renamed = "第一季驗收工作";
  await input.fill(renamed);
  const saving = page.waitForResponse(response => response.request().method() === "PATCH" && response.url().includes("/api/report-presentations/"));
  await page.getByRole("button", { name: "儲存工作名稱", exact: true }).click();
  assert.equal((await saving).status(), 200);
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).waitFor();
  await page.waitForFunction(expected => document.querySelector('[role="combobox"]')?.textContent === expected, renamed);
  for (const [button, filename] of [[pptx, "年度 客戶報告.pptx"], [page.getByRole("button", { name: "下載原始 DOCX", exact: true }), name]]) {
    const downloading = page.waitForEvent("download");
    await button.click();
    const download = await downloading;
    assert.equal(download.suggestedFilename(), filename);
    await download.saveAs(output + "/" + filename);
  }
  assert.deepEqual(await readFile(output + "/" + name), original);
  await page.reload();
  await pptx.waitFor();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), renamed);
  assert.equal(await selector.innerText(), renamed);
  await page.locator("input[type=file]").setInputFiles({ name: "第二份測試.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: original });
  await page.getByRole("button", { name: "上傳並轉換", exact: true }).click();
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).waitFor();
  await page.waitForFunction(() => document.querySelector('[role="combobox"]')?.textContent === "第二份測試.docx");
  await selector.click();
  await page.getByRole("option", { name: renamed, exact: true }).click();
  await pptx.waitFor();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), renamed);
  const longName = "年度跨部門與客戶聯合驗收報告".repeat(8);
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).fill(longName);
  await page.getByRole("button", { name: "儲存工作名稱", exact: true }).click();
  await page.waitForFunction(expected => document.querySelector('[role="combobox"]')?.textContent === expected, longName);
  await page.screenshot({ path: output + "/desktop.png", fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
  await selector.click();
  await page.waitForFunction(() => {
    const menu = document.querySelector('[role="listbox"]')?.closest('.MuiPaper-root');
    return menu && getComputedStyle(menu).opacity === "1" && getComputedStyle(menu).transform === "none";
  });
  const option = await page.getByRole("option", { name: longName, exact: true }).boundingBox();
  assert.ok(option.x >= 0 && option.x + option.width <= 390);
  await page.screenshot({ path: output + "/mobile-menu.png", fullPage: true, animations: "disabled" });
  await page.getByRole("option", { name: longName, exact: true }).click();
  await page.getByRole("listbox").waitFor({ state: "hidden" });
  await page.screenshot({ path: output + "/mobile.png", fullPage: true, animations: "disabled" });
  await context.close();
  console.log("PASS original filename labels, persistent rename, named PPTX, byte-identical DOCX, multiple jobs, long names desktop/mobile");
} finally {
  await browser.close();
}