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
const output = "/tmp/dpt-preview-fix-browser";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true, args: ["--no-proxy-server", `--host-resolver-rules=MAP sedashboard.test.xyz ${ip}`] });
try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 1000 }, acceptDownloads: true });
  const external = [];
  const pageErrors = [];
  const identifier = "11111111-1111-4111-8111-111111111111";
  const pdfs = {
    source: await readFile("/tmp/dpt013-clean-browser/source.pdf"),
    presentation: await readFile("/tmp/dpt013-clean-browser/presentation.pdf")
  };
  let failLoad = true;
  const workerTypes = [];
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) { external.push(url.origin); return route.abort(); }
    if (url.pathname === "/api/auth/profile") return route.fulfill({ json: { user: { user_type: "user", acct_uuid: "synthetic-preview", username: "synthetic-preview", orgs: [] } } });
    if (url.pathname === "/api/get_sendtasks") return route.fulfill({ json: { status: "success", data: [] } });
    if (url.pathname === "/api/system/config") return route.fulfill({ json: { announcement: "" } });
    if (url.pathname === "/api/report-presentations/" + identifier) return route.fulfill({ json: {
      job_id: identifier, display_name: "123.docx", original_filename: "123.docx", output_filename: "123.pptx",
      status: "completed", service_mode: "active", created_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 3600000).toISOString(), downloadable: true, source_downloadable: true,
      pdf_enabled: true, pdf_exports: { source: { state: "ready", pages: 3 }, presentation: { state: "ready", pages: 29 } }
    } });
    const kind = /\/pdf\/(source|presentation)$/.exec(url.pathname)?.[1];
    if (kind) {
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
  }
  await nonblank(canvas);
  assert.equal(await page.getByRole("combobox", { name: "目前工作", exact: true }).innerText(), "123");
  await page.getByRole("button", { name: "重新命名工作", exact: true }).click();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), "123");
  await page.getByRole("textbox", { name: "工作名稱", exact: true }).fill("未儲存名稱");
  await page.getByRole("button", { name: "取消編輯工作名稱", exact: true }).click();
  await page.getByRole("button", { name: "重新命名工作", exact: true }).click();
  assert.equal(await page.getByRole("textbox", { name: "工作名稱", exact: true }).inputValue(), "123");
  await page.getByRole("button", { name: "取消編輯工作名稱", exact: true }).click();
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
  await nonblank(page.getByLabel("原文件 PDF 預覽", { exact: true }));
  await page.screenshot({ path: output + "/desktop.png", fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
  await page.getByRole("region", { name: "文件預覽", exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: output + "/mobile.png", animations: "disabled" });
  assert.deepEqual(external, []);
  assert.deepEqual(pageErrors, []);
  console.log("PASS actual Nginx JS module MIME, reload recovers preview, nonblank dual PDF canvas, default name without docx, _doc/_ppt downloads, desktop/mobile, no external requests");
  await context.close();
} finally {
  await browser.close();
}