import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.DPT_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.DPT_REPORT_UI_URL || "http://127.0.0.1:15173";
assert.ok(["http://127.0.0.1:15173", "http://127.0.0.1:15174"].includes(new URL(base).origin), "Refusing non-fixture UI");
const output = "/tmp/dpt-ui-regression";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true });
let passed = 0;

async function check(name, operation) {
  await operation();
  passed++;
  console.log(`PASS ${name}`);
}

async function session(username, viewport = { width: 1366, height: 900 }) {
  const context = await browser.newContext({ viewport, acceptDownloads: true });
  await context.route("**/*", route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  await context.addInitScript(username => {
    if (!sessionStorage.getItem("fixture-initialized")) {
      localStorage.setItem("accessToken", "fixture." + btoa(JSON.stringify({ username, exp: Math.floor(Date.now() / 1000) + 3600 })) + ".fixture");
      sessionStorage.setItem("fixture-initialized", "true");
    }
  }, username);
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  return { page, context };
}

async function open(page, customer = true) {
  await page.goto(base + (customer ? "/customer/report-presentations" : "/report-presentations"), { waitUntil: "domcontentloaded" });
  await page.getByRole("heading", { name: "報告轉簡報", exact: true }).waitFor();
}

async function file(page, kind = "normal") {
  if (!await page.locator("input[type=file]").count()) await page.getByRole("button", { name: "新增轉換", exact: true }).click();
  const response = await page.context().request.get(base + `/__fixtures__/${kind}.docx`);
  assert.equal(response.status(), 200);
  await page.locator("input[type=file]").setInputFiles({ name: kind + ".docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: await response.body() });
}

const upload = page => page.getByRole("button", { name: "上傳並轉換", exact: true }).click();
const download = page => page.getByRole("button", { name: "下載 PPTX", exact: true });
const refresh = page => page.getByRole("button", { name: "重新整理工作狀態", exact: true }).click();
const id = "11111111-1111-1111-1111-111111111111";
const otherId = "22222222-2222-2222-2222-222222222222";
const statusPath = "**/api/report-presentations/";
const status = (changes = {}) => ({ job_id: id, display_name: "測試工作一", original_filename: "normal.docx", status: "queued", stage: "queued", queue_position: 1, ahead_count: 0, created_at: new Date().toISOString(), missing_items: [], downloadable: false, ...changes });

try {
  const customer = await session("customer-a");
  const page = customer.page;
  let normalId;
  await check("real customer upload, conversion and downloaded PPTX", async () => {
    await open(page);
    await file(page);
    const submitted = page.waitForResponse(response => response.url().endsWith("/api/report-presentations") && response.request().method() === "POST");
    await upload(page);
    normalId = (await (await submitted).json()).job_id;
    await download(page).waitFor({ timeout: 45000 });
    const saving = page.waitForEvent("download");
    await download(page).click();
    const saved = await saving;
    assert.equal(saved.suggestedFilename(), "normal.pptx");
    const artifact = path.join(output, "normal.pptx");
    await saved.saveAs(artifact);
    assert.deepEqual([...((await readFile(artifact)).subarray(0, 4))], [80, 75, 3, 4]);
    assert.ok((await readFile(artifact)).length > 100000);
  });
  await check("real missing confirmation, reload recovery and publication", async () => {
    await file(page, "missing");
    await upload(page);
    const confirm = page.getByRole("button", { name: "繼續產生，缺漏留空", exact: true });
    await confirm.waitFor({ timeout: 45000 });
    assert.ok(await page.getByText("客戶名稱", { exact: true }).isVisible());
    await page.reload({ waitUntil: "domcontentloaded" });
    await confirm.waitFor();
    await confirm.click();
    await download(page).waitFor({ timeout: 45000 });
    const saving = page.waitForEvent("download");
    await download(page).click();
    await (await saving).saveAs(path.join(output, "missing.pptx"));
    await page.screenshot({ path: path.join(output, "customer-desktop.png"), fullPage: true });
  });
  await check("mobile layout fits and file selection remains keyboard reachable", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth);
    await page.getByRole("button", { name: "新增轉換", exact: true }).click();
    const choose = page.getByRole("button", { name: "選擇 DOCX", exact: true });
    await choose.focus();
    assert.ok(await choose.evaluate(element => element === document.activeElement));
    await page.getByRole("combobox", { name: "目前工作", exact: true }).click();
    await page.getByRole("option", { name: "missing.docx", exact: true }).click();
    await download(page).waitFor();
    await page.screenshot({ path: path.join(output, "customer-mobile.png"), fullPage: true });
  });
  await check("download error persists and never emits a download", async () => {
    let saved = 0;
    page.on("download", () => saved++);
    await page.route("**/api/report-presentations/*/download", route => route.fulfill({ status: 410, json: { detail: "artifact_unavailable" } }));
    await download(page).click();
    await page.getByText("簡報尚不可下載，或已到期。", { exact: true }).waitFor();
    await page.getByText("轉換完成", { exact: true }).waitFor();
    assert.equal(saved, 0);
    await page.unroute("**/api/report-presentations/*/download");
  });
  await check("logout clears IDs and sibling customer cannot fetch or download", async () => {
    await page.getByRole("button", { name: "登出", exact: true }).click();
    assert.deepEqual(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith("report-presentations:"))), []);
    const sibling = await session("customer-b");
    await open(sibling.page);
    assert.ok(await sibling.page.getByRole("heading", { name: "上傳報告", exact: true }).isVisible());
    const results = await sibling.page.evaluate(async identifier => {
      const headers = { Authorization: "Bearer " + localStorage.getItem("accessToken") };
      return Promise.all(["", "/download"].map(async suffix => (await fetch("/api/report-presentations/" + identifier + suffix, { headers })).status));
    }, normalId);
    assert.deepEqual(results, [404, 404]);
    await sibling.context.close();
  });
  await customer.context.close();

  const internal = await session("internal");
  const view = internal.page;
  await view.route("**/api/get_sendtasks", route => route.fulfill({ json: { status: "success", data: [] } }));
  let value = status();
  let reads = 0;
  let writes = 0;
  let uploadMode = "success";
  let cancelMode = "success";
  await view.route(statusPath + "**", async route => {
    const url = route.request().url();
    if (url.endsWith("/cancel")) {
      if (cancelMode === "completed") {
        value = status({ status: "completed", stage: "completed" });
        return route.fulfill({ json: { status: "ready" } });
      }
      if (cancelMode === "network") return route.abort("failed");
      value = status({ status: "cancelled", stage: "cancelled", error_code: "cancel_requested" });
      return route.fulfill({ json: { status: "cancel_requested" } });
    }
    reads++;
    return route.fulfill({ json: value });
  });
  await view.route("**/api/report-presentations", async route => {
    writes++;
    if (uploadMode === "disabled") return route.fulfill({ status: 503, json: { detail: "report_feature_disabled" } });
    if (uploadMode === "network") return route.abort("failed");
    if (uploadMode === "slow") await new Promise(resolve => setTimeout(resolve, 300));
    return route.fulfill({ status: 202, json: { job_id: id, status: "queued" } });
  });
  await check("internal navigation and double submission guard", async () => {
    await open(view, false);
    assert.equal(await view.getByRole("link", { name: "報告轉簡報", exact: true }).count(), 1);
    await file(view);
    uploadMode = "slow";
    await view.getByRole("button", { name: "上傳並轉換", exact: true }).evaluate(element => { element.click(); element.click(); });
    await view.getByText("等待第 1 件，前方 0 件", { exact: true }).waitFor();
    assert.equal(writes, 1);
    uploadMode = "success";
    await view.mouse.move(1000, 700);
    await view.waitForFunction(() => document.querySelector('.brand-root')?.parentElement.parentElement.getBoundingClientRect().width < 150);
    await view.screenshot({ path: path.join(output, "internal-desktop.png"), fullPage: true });
  });
  await check("internal mobile controls and content stay in bounds", async () => {
    await view.setViewportSize({ width: 390, height: 844 });
    await view.waitForFunction(() => {
      const heading = Array.from(document.querySelectorAll('h1')).find(element => element.textContent === '報告轉簡報');
      return heading && heading.getBoundingClientRect().left < 50;
    });
    const bounds = await view.getByRole("region", { name: "本人轉換工作" }).boundingBox();
    assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 390);
    assert.ok(await view.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await view.screenshot({ path: path.join(output, "internal-mobile.png"), fullPage: true });
    await view.setViewportSize({ width: 1366, height: 900 });
  });
  await check("FIFO label and cancellation reaches terminal without polling", async () => {
    value = status({ queue_position: 2, ahead_count: 1 });
    await refresh(view);
    await view.getByText("等待第 2 件，前方 1 件", { exact: true }).waitFor();
    await view.getByRole("button", { name: "取消工作", exact: true }).click();
    await view.getByText("已取消", { exact: true }).waitFor();
    assert.equal(await view.getByText("暫時無法完成操作，請稍後重新整理工作狀態。", { exact: true }).count(), 0);
    const stopped = reads;
    await new Promise(resolve => setTimeout(resolve, 2300));
    assert.equal(reads, stopped);
  });
  await check("cancel racing with completion displays actual completed state", async () => {
    value = status({ status: "running", stage: "parsing" });
    cancelMode = "completed";
    await refresh(view);
    await view.getByRole("button", { name: "取消工作", exact: true }).click();
    await view.getByText("轉換完成", { exact: true }).waitFor();
    assert.equal(await view.getByText("已取消", { exact: true }).count(), 0);
    cancelMode = "success";
  });
  await check("uncertain cancellation warns until refreshed terminal state confirms outcome", async () => {
    value = status({ status: "running", stage: "parsing" });
    cancelMode = "network";
    await refresh(view);
    await view.getByRole("button", { name: "取消工作", exact: true }).click();
    const warning = view.getByText("取消請求未獲確認，正在重新查詢工作狀態；未自動重送取消。", { exact: true });
    await warning.waitFor();
    assert.equal(await view.getByText("已取消", { exact: true }).count(), 0);
    value = status({ status: "cancelled", error_code: "cancel_requested" });
    await refresh(view);
    await view.getByText("已取消", { exact: true }).waitFor();
    await warning.waitFor({ state: "hidden" });
    cancelMode = "success";
  });
  await check("disabled and network uncertainty persist without auto resend", async () => {
    await file(view);
    uploadMode = "disabled";
    await upload(view);
    await view.getByText("報告轉簡報功能尚未啟用。", { exact: true }).waitFor();
    uploadMode = "network";
    await upload(view);
    const message = view.getByText("連線中斷或伺服器未回覆，無法確認工作是否已建立；未自動重新上傳。", { exact: true });
    await message.waitFor();
    assert.equal(writes, 3);
    await view.getByRole("combobox", { name: "目前工作", exact: true }).click();
    await view.getByRole("option", { name: "測試工作一", exact: true }).click();
    await refresh(view);
    await view.getByText("已取消", { exact: true }).waitFor();
    await message.waitFor({ state: "hidden" });
    assert.equal(writes, 3);
  });
  await check("expiry disables download and failed conversion uses safe text", async () => {
    value = status({ status: "completed", expires_at: new Date(Date.now() - 1000).toISOString(), downloadable: true });
    await refresh(view);
    await view.getByText("已到期", { exact: true }).waitFor();
    assert.ok(await download(view).isDisabled());
    value = status({ status: "failed", error_code: "conversion_timeout" });
    await refresh(view);
    await view.getByText("轉換超時，請檢查文件後重新上傳。", { exact: true }).waitFor();
  });
  await check("switching jobs rejects a delayed previous response", async () => {
    await view.unroute(statusPath + "**");
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    let requested;
    const waiting = new Promise(resolve => { requested = resolve; });
    await view.route(statusPath + id, async route => {
      requested();
      await gate;
      await route.fulfill({ json: status({ status: "failed", error_code: "source_integrity" }) }).catch(() => {});
    });
    await view.route(statusPath + otherId, route => route.fulfill({ json: status({ job_id: otherId, display_name: "測試工作二", status: "completed", downloadable: false }) }));
    await view.evaluate(({ first, second }) => sessionStorage.setItem('report-presentations:["user","internal"]', JSON.stringify([first, second])), { first: id, second: otherId });
    await view.reload({ waitUntil: "domcontentloaded" });
    await waiting;
    await view.getByRole("combobox", { name: "目前工作", exact: true }).click();
    await view.getByRole("option", { name: "測試工作二", exact: true }).click();
    await view.getByText("轉換完成", { exact: true }).waitFor();
    release();
    await new Promise(resolve => setTimeout(resolve, 100));
    assert.equal(await view.getByText("來源文件完整性檢查失敗，請重新上傳。", { exact: true }).count(), 0);
    await view.unroute(statusPath + id);
    await view.unroute(statusPath + otherId);
  });
  await check("leaving the page aborts in-flight report requests", async () => {
    let started;
    const requestStarted = new Promise(resolve => { started = resolve; });
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await view.route(statusPath + otherId, async route => {
      started();
      await gate;
      await route.fulfill({ json: status({ job_id: otherId }) }).catch(() => {});
    });
    await view.evaluate(identifier => {
      globalThis.__reportAborted = false;
      const originalOpen = XMLHttpRequest.prototype.open;
      const originalAbort = XMLHttpRequest.prototype.abort;
      XMLHttpRequest.prototype.open = function (...argumentsList) {
        this.__reportRequest = String(argumentsList[1]).endsWith(identifier);
        return originalOpen.apply(this, argumentsList);
      };
      XMLHttpRequest.prototype.abort = function () {
        if (this.__reportRequest) globalThis.__reportAborted = true;
        return originalAbort.call(this);
      };
    }, otherId);
    await refresh(view);
    await requestStarted;
    await view.getByRole("link", { name: "更換密碼", exact: true }).click();
    await view.waitForURL("**/change-password");
    release();
    assert.ok(await view.evaluate(() => globalThis.__reportAborted));
  });
  await internal.context.close();

  const expiredAuth = await session("customer-a");
  await check("401 uses existing logout and login flow", async () => {
    await expiredAuth.page.route("**/api/report-presentations", route => route.fulfill({ status: 401, json: { detail: "expired" } }));
    await open(expiredAuth.page);
    await file(expiredAuth.page);
    await upload(expiredAuth.page);
    await expiredAuth.page.waitForURL("**/session/signin");
    assert.equal(await expiredAuth.page.evaluate(() => localStorage.getItem("accessToken")), null);
  });
  await expiredAuth.context.close();

  const platform = await session("platform");
  await check("platform admin cannot access page, menu or API", async () => {
    await platform.page.goto(base + "/report-presentations", { waitUntil: "commit" });
    await platform.page.waitForURL("**/admin/announcement");
    await platform.page.getByRole("heading", { name: "系統設定", exact: true }).waitFor();
    assert.equal(await platform.page.getByRole("link", { name: "報告轉簡報", exact: true }).count(), 0);
    const forbidden = await platform.page.evaluate(async identifier => (await fetch("/api/report-presentations/" + identifier, { headers: { Authorization: "Bearer " + localStorage.getItem("accessToken") } })).status, normalId);
    assert.equal(forbidden, 403);
  });
  await platform.context.close();
  console.log(`PASS ${passed} browser scenarios; artifacts: ${output}`);
} finally {
  await browser.close();
}