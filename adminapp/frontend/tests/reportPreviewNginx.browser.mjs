import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, readFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.DPT_PLAYWRIGHT_MODULE || "playwright");
const container = JSON.parse(execFileSync("docker", ["inspect", "dpt-preview-fix-nginx"], { encoding: "utf8" }))[0];
assert.deepEqual(Object.keys(container.NetworkSettings.Networks), ["dpt-preview-fix-tests"]);
const ip = container.NetworkSettings.Networks["dpt-preview-fix-tests"].IPAddress;
const base = "http://sedashboard.test.xyz";
const deviceScaleFactor = Number(process.env.DPT_PREVIEW_DPR || 1);
assert.ok([1, 2].includes(deviceScaleFactor));
const output = process.env.DPT_PREVIEW_OUTPUT || "/tmp/dpt-preview-fix-browser";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true, args: ["--no-proxy-server", `--host-resolver-rules=MAP sedashboard.test.xyz ${ip}`] });
try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 1000 }, deviceScaleFactor, acceptDownloads: true });
  const external = [];
  const pageErrors = [];
  const identifier = "11111111-1111-4111-8111-111111111111";
  const pdfs = {
    source: await readFile("/tmp/dpt013-clean-browser/source.pdf"),
    presentation: await readFile("/tmp/dpt013-clean-browser/presentation.pdf")
  };
  let failLoad = true;
  let sourceReady = false;
  let displayName = "123.docx";
  let expiresAt = new Date(Date.now() + 3600000).toISOString();
  let statusRequests = 0;
  const pdfRequests = { presentation: 0, source: 0 };
  const workerTypes = [];
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) { external.push(url.origin); return route.abort(); }
    if (url.pathname === "/api/auth/profile") return route.fulfill({ json: { user: { user_type: "user", acct_uuid: "synthetic-preview", username: "synthetic-preview", orgs: [] } } });
    if (url.pathname === "/api/get_sendtasks") return route.fulfill({ json: { status: "success", data: [] } });
    if (url.pathname === "/api/system/config") return route.fulfill({ json: { announcement: "" } });
    if (url.pathname === "/api/report-presentations/" + identifier && route.request().method() === "PATCH") {
      displayName = route.request().postDataJSON().display_name;
      return route.fulfill({ json: { display_name: displayName } });
    }
    if (url.pathname === "/api/report-presentations/" + identifier) {
      statusRequests += 1;
      return route.fulfill({ json: {
      job_id: identifier, display_name: displayName, original_filename: "123.docx", output_filename: "123.pptx",
      status: "completed", service_mode: "active", created_at: new Date().toISOString(),
      expires_at: expiresAt, downloadable: true, source_downloadable: true,
      missing_items: Array.from({ length: 12 }, (_, index) => ({ target: `figures.${index + 1}`, reason: "empty" })),
      pdf_enabled: true, pdf_exports: { source: { state: sourceReady ? "ready" : "queued", pages: 3 }, presentation: { state: "ready", pages: 29 } }
    } });
    }
    const kind = /\/pdf\/(source|presentation)$/.exec(url.pathname)?.[1];
    if (kind) {
      pdfRequests[kind] += 1;
      if (failLoad) { failLoad = false; return route.fulfill({ status: 503, json: { detail: "report_temporarily_unavailable" } }); }
      return route.fulfill({ contentType: "application/pdf", body: pdfs[kind] });
    }
    if (url.pathname.startsWith("/api/")) return route.fulfill({ json: [] });
    return route.continue();
  });
  await context.addInitScript(({ origin, identifier }) => {
    if (location.origin !== origin) return;
    localStorage.setItem("accessToken", "fixture." + btoa(JSON.stringify({ username: "synthetic-preview", exp: Math.floor(Date.now() / 1000) + 3600 })) + ".fixture");
    sessionStorage.setItem('report-presentations:["user","synthetic-preview"]', JSON.stringify([identifier]));
  }, { origin: base, identifier });
  const page = await context.newPage();
  page.setDefaultTimeout(20000);
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("response", response => {
    if (/pdf\.worker.*\.mjs$/.test(new URL(response.url()).pathname)) workerTypes.push(response.headers()["content-type"]);
  });
  await page.goto(base + "/report-presentations");
  await page.getByRole("button", { name: "重新載入預覽", exact: true }).waitFor();
  await page.getByRole("button", { name: "重新載入預覽", exact: true }).click();
  const canvas = page.getByLabel("簡報 PDF 預覽", { exact: true });
  await canvas.waitFor();
  async function nonblank(target) {
    await target.evaluate(element => new Promise((resolve, reject) => {
      const start = Date.now();
      function check() {
        const pixels = element.getContext("2d").getImageData(0, 0, element.width, element.height).data;
        let dark = 0;
        for (let index = 0; index < pixels.length; index += 16) if (pixels[index + 3] && pixels[index] + pixels[index + 1] + pixels[index + 2] < 650) dark += 1;
        if (dark > 100) resolve();
        else if (Date.now() - start > 15000) reject(new Error("Nginx preview canvas remained blank"));
        else requestAnimationFrame(check);
      }
      check();
    }));
    const size = await target.evaluate(element => ({ width: element.width, height: element.height }));
    assert.ok(size.width > 0 && size.width <= 12000);
    assert.ok(size.height > 0 && size.height <= 12000);
    assert.ok(size.width * size.height <= 8000000);
  }
  await nonblank(canvas);
  const details = page.getByRole("region", { name: "工作內容", exact: true });
  const preview = page.getByRole("region", { name: "文件預覽", exact: true });
  const layout = { details: await details.boundingBox(), preview: await preview.boundingBox() };
  assert.ok(layout.preview.x > layout.details.x + layout.details.width);
  assert.ok(Math.abs(layout.preview.y - layout.details.y) < 2);
  assert.ok(layout.preview.y < 400, "Desktop preview must start in the first viewport");
  assert.equal(await page.getByRole("tab", { name: "簡報 PPTX", exact: true }).getAttribute("aria-selected"), "true");
  await page.screenshot({ path: output + "/presentation-desktop.png", animations: "disabled" });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
  await nonblank(canvas);
  const laptopPreview = await preview.boundingBox();
  assert.ok(laptopPreview.y >= 60 && laptopPreview.y < 300);
  await page.screenshot({ path: output + "/presentation-laptop.png", animations: "disabled" });
  await page.setViewportSize({ width: 1366, height: 1000 });
  const requestsAfterLoad = { ...pdfRequests };
  await page.getByRole("button", { name: "下一頁", exact: true }).click();
  await page.getByRole("button", { name: "放大", exact: true }).click();
  await nonblank(canvas);
  const previousStatusRequests = statusRequests;
  sourceReady = true;
  const refreshed = page.waitForResponse(response => response.url().endsWith("/api/report-presentations/" + identifier));
  await page.getByRole("button", { name: "重新整理工作狀態", exact: true }).click();
  await refreshed;
  assert.ok(statusRequests > previousStatusRequests);
  await page.getByRole("tab", { name: "原始 DOCX", exact: true }).click();
  const sourceCanvas = page.getByLabel("原文件 PDF 預覽", { exact: true });
  await nonblank(sourceCanvas);
  await sourceCanvas.evaluate(element => { element.parentElement.scrollTop = 80; });
  const sourceScroll = await sourceCanvas.evaluate(element => element.parentElement.scrollTop);
  await page.getByRole("button", { name: "下一頁", exact: true }).click();
  await page.getByRole("button", { name: "縮小", exact: true }).click();
  await nonblank(sourceCanvas);
  const requestsAfterBoth = { ...pdfRequests };
  assert.equal(requestsAfterBoth.presentation, requestsAfterLoad.presentation);
  assert.equal(requestsAfterBoth.source, 1);
  await page.getByRole("tab", { name: "簡報 PPTX", exact: true }).click();
  assert.equal(await page.getByRole("spinbutton", { name: "預覽頁碼", exact: true }).inputValue(), "2");
  assert.equal(await page.getByRole("combobox", { name: "預覽縮放", exact: true }).innerText(), "125%");
  await nonblank(canvas);
  assert.equal(await page.getByRole("combobox", { name: "目前工作", exact: true }).innerText(), "123");
  await page.getByRole("button", { name: "重新命名工作", exact: true }).click();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), "123");
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).fill("未儲存名稱");
  await page.getByRole("button", { name: "取消編輯工作名稱", exact: true }).click();
  await page.getByRole("button", { name: "重新命名工作", exact: true }).click();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), "123");
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).fill("預覽保留測試");
  await page.getByRole("button", { name: "儲存工作名稱", exact: true }).click();
  await page.getByRole("heading", { name: "預覽保留測試", exact: true }).waitFor();
  assert.equal(await page.getByRole("spinbutton", { name: "預覽頁碼", exact: true }).inputValue(), "2");
  assert.deepEqual(pdfRequests, requestsAfterBoth);
  await page.getByRole("button", { name: "下載原始 DOCX", exact: true }).scrollIntoViewIfNeeded();
  const stickyPosition = await preview.boundingBox();
  assert.ok(stickyPosition.y >= 64 && stickyPosition.y < 400, "Right preview stays visible while scrolling details");
  await page.getByRole("heading", { name: "報告轉簡報", exact: true }).scrollIntoViewIfNeeded();
  assert.ok(workerTypes.length > 0, "PDF worker must be served by actual Nginx");
  assert.ok(workerTypes.every(type => type?.includes("javascript")), JSON.stringify(workerTypes));
  await page.getByRole("button", { name: "重新載入預覽", exact: true }).waitFor({ state: "hidden" });
  for (const [kind, tab, command, filename] of [
    ["presentation", "簡報 PPTX", "下載簡報 PDF", "123_ppt.pdf"],
    ["source", "原始 DOCX", "下載原文件 PDF", "123_doc.pdf"]
  ]) {
    await page.getByRole("tab", { name: tab, exact: true }).click();
    const downloading = page.waitForEvent("download");
    await page.getByRole("button", { name: command, exact: true }).click();
    const saved = await downloading;
    assert.equal(saved.suggestedFilename(), filename);
    await saved.saveAs(output + "/" + filename);
    assert.deepEqual(await readFile(output + "/" + filename), pdfs[kind]);
  }
  assert.equal(await page.getByRole("spinbutton", { name: "預覽頁碼", exact: true }).inputValue(), "2");
  assert.equal(await page.getByRole("combobox", { name: "預覽縮放", exact: true }).innerText(), "75%");
  await nonblank(sourceCanvas);
  assert.equal(await sourceCanvas.evaluate(element => element.parentElement.scrollTop), sourceScroll);
  if (deviceScaleFactor === 2) {
    await page.getByRole("button", { name: "全螢幕預覽", exact: true }).click();
    await page.waitForFunction(() => document.fullscreenElement !== null);
    const originalWidth = await sourceCanvas.evaluate(element => element.width);
    await page.getByRole("combobox", { name: "預覽縮放", exact: true }).click();
    await page.getByRole("option", { name: "200%", exact: true }).click();
    await page.waitForFunction(width => document.querySelector('canvas[aria-label="原文件 PDF 預覽"]')?.width !== width, originalWidth);
    await nonblank(sourceCanvas);
    const size = await sourceCanvas.evaluate(element => ({ width: element.width, height: element.height,
      cssWidth: parseFloat(element.style.width), cssHeight: parseFloat(element.style.height) }));
    assert.ok(size.cssWidth * size.cssHeight * deviceScaleFactor ** 2 > 8000000, "DPR2 at 200% must exercise ratio limiting");
    assert.ok(size.width < Math.floor(size.cssWidth * deviceScaleFactor));
    const enlargedWidth = size.cssWidth;
    await page.getByRole("button", { name: "符合寬度", exact: true }).click();
    assert.equal(await page.getByRole("combobox", { name: "預覽縮放", exact: true }).innerText(), "100%");
    await page.waitForFunction(width => parseFloat(document.querySelector('canvas[aria-label="原文件 PDF 預覽"]')?.style.width) !== width, enlargedWidth);
    await nonblank(sourceCanvas);
    await page.evaluate(() => document.exitFullscreen());
    await page.waitForFunction(() => document.fullscreenElement === null);
  }
  await page.screenshot({ path: output + "/desktop.png", fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
  await page.waitForFunction(() => parseFloat(document.querySelector('canvas[aria-label="原文件 PDF 預覽"]')?.style.width) <= innerWidth);
  await nonblank(sourceCanvas);
  await page.getByRole("region", { name: "文件預覽", exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: output + "/mobile.png", animations: "disabled" });
  const requestsBeforeLeaving = { ...pdfRequests };
  await page.getByRole("button", { name: "新增轉換", exact: true }).click();
  assert.equal(await page.locator("canvas").count(), 0);
  await page.getByRole("combobox", { name: "目前工作", exact: true }).click();
  await page.getByRole("option", { name: "預覽保留測試", exact: true }).click();
  await nonblank(page.getByLabel("簡報 PDF 預覽", { exact: true }));
  assert.equal(pdfRequests.presentation, requestsBeforeLeaving.presentation + 1);
  assert.equal(pdfRequests.source, requestsBeforeLeaving.source);
  assert.equal(await page.getByRole("spinbutton", { name: "預覽頁碼", exact: true }).inputValue(), "1");
  await page.getByRole("tab", { name: "原始 DOCX", exact: true }).click();
  await nonblank(page.getByLabel("原文件 PDF 預覽", { exact: true }));
  assert.equal(pdfRequests.source, requestsBeforeLeaving.source + 1);
  expiresAt = new Date(Date.now() - 1000).toISOString();
  await page.getByRole("button", { name: "重新整理工作狀態", exact: true }).click();
  await page.getByRole("tabpanel", { name: "原始 DOCX", exact: true }).getByText("文件已到期，無法預覽或下載 PDF。", { exact: true }).waitFor();
  await page.waitForFunction(() => document.querySelectorAll("canvas").length === 0);
  const requestsAfterExpiry = { ...pdfRequests };
  await page.getByRole("tab", { name: "簡報 PPTX", exact: true }).click();
  await page.getByRole("tabpanel", { name: "簡報 PPTX", exact: true }).getByText("文件已到期，無法預覽或下載 PDF。", { exact: true }).waitFor();
  assert.deepEqual(pdfRequests, requestsAfterExpiry);
  assert.deepEqual(external, []);
  assert.deepEqual(pageErrors, []);
  console.log(`PASS DPR${deviceScaleFactor}: first-viewport right sticky preview, tabs preserve page/zoom, refresh/rename reuse loaded PDFs, dual nonblank canvas within 8MP/12k, fullscreen zoom, downloads, desktop/mobile, no external requests`);
  await context.close();
} finally {
  await browser.close();
}