import assert from "node:assert/strict";
import { test } from "node:test";
import {
  canUseReports, reportSessionKey, clearReportSession, readReportJobs, saveReportJobs,
  validateReportFile, validatePresentationDownload, REPORT_MIME, SOURCE_MIME, reportClient, reportStateLabel, reportJobLabel, reportDownloadName, droppedReportFile, reportJobError, validOutputName, pdfDownloadName, reportStillUpdating, pdfPreviewCanvasSize
} from "../src/app/views/report-presentations/reportPresentation.js";

const identifier = "12345678-1234-1234-1234-123456789012";
function storage() {
  const values = {};
  Object.defineProperties(values, {
    getItem: { value: key => values[key] ?? null },
    setItem: { value: (key, value) => { values[key] = value; } },
    removeItem: { value: key => { delete values[key]; } }
  });
  return values;
}

test("role and stable customer identity remain separated", () => {
  for (const user_type of ["admin", "user", "customer"]) assert.ok(canUseReports({ user_type }));
  for (const user_type of ["platform_admin", "unknown", undefined]) assert.ok(!canUseReports({ user_type }));
  const first = reportSessionKey({ user_type: "customer", acct_uuid: "parent", customer_uuid: "first" });
  const second = reportSessionKey({ user_type: "customer", acct_uuid: "parent", customer_uuid: "second" });
  assert.notEqual(first, second);
  assert.equal(reportSessionKey({ user_type: "customer", acct_uuid: "parent" }), null);
});

test("session retains only known IDs and logout clears all report scopes", () => {
  const store = storage();
  store.setItem("unrelated", "preserve");
  const key = reportSessionKey({ user_type: "user", acct_uuid: "first" });
  saveReportJobs(key, [identifier, identifier, "private filename.docx", "../../escape"], store);
  assert.deepEqual(readReportJobs(key, store), [identifier]);
  assert.deepEqual(readReportJobs(reportSessionKey({ user_type: "user", acct_uuid: "second" }), store), []);
  clearReportSession(store);
  assert.deepEqual(readReportJobs(key, store), []);
  assert.equal(store.getItem("unrelated"), "preserve");
});

test("file boundaries use filename and size, not MIME alone", () => {
  assert.equal(validateReportFile({ name: "REPORT.DOCX", size: 20 * 1024 ** 2 }), null);
  for (const file of [null, { name: "report.docm", size: 1 }, { name: "report.docx", size: 0 }, { name: "report.docx", size: 20 * 1024 ** 2 + 1 }]) assert.ok(validateReportFile(file));
});

test("downloads reject HTML, JSON and corrupt bytes without saving", async () => {
  const zip = new Blob([new Uint8Array([80, 75, 3, 4])]);
  assert.equal(await validatePresentationDownload({ headers: { "content-type": REPORT_MIME }, data: zip }), zip);
  for (const response of [
    { headers: { "content-type": "application/json" }, data: zip },
    { headers: { "content-type": REPORT_MIME }, data: new Blob(["<html>"]) }
  ]) await assert.rejects(validatePresentationDownload(response), error => error.code === "download_invalid");
});

test("confirmation echoes the exact server revision and missing list", async () => {
  const calls = [];
  const client = reportClient({ post: async (...args) => { calls.push(args); return { data: { accepted: true } }; } });
  const job = { job_id: identifier, source_sha256: "hash", parse_revision: "revision", missing_items: [{ target: "figures.7", reason: "not_found" }] };
  await client.confirm(job, "signal");
  assert.deepEqual(calls[0][1], { source_sha256: "hash", parse_revision: "revision", missing_items: job.missing_items, accepted: true });
  assert.equal(calls[0][2].signal, "signal");
  await assert.rejects(client.cancel("../other"));
});

test("queue label never invents an ETA or percentage", () => {
  assert.equal(reportStateLabel({ status: "queued", queue_position: 2, ahead_count: 1 }), "等待第 2 件，前方 1 件");
  assert.equal(reportStateLabel({ status: "running", stage: "parsing" }), "解析文件中");
  assert.equal(reportStateLabel({ status: "awaiting_confirmation" }), "等待確認缺漏");
});

test("job names and both downloads use original filename rather than renamed label", async () => {
  const job = { original_filename: "年度 測試報告.docx", display_name: "自訂工作名稱" };
  assert.equal(reportJobLabel(job), "自訂工作名稱");
  assert.equal(reportJobLabel({ original_filename: "年度 報告.DOCX" }), "年度 報告");
  assert.equal(reportJobLabel({ original_filename: "123.docx", display_name: "123.docx" }), "123");
  assert.equal(reportJobLabel({ original_filename: "123.docx", display_name: "自訂.docx" }), "自訂.docx");
  assert.equal(reportDownloadName(job), "年度 測試報告.pptx");
  assert.equal(reportDownloadName(job, true), "年度 測試報告.docx");
  assert.equal(reportDownloadName({ original_filename: "UPPER.DOCX" }), "UPPER.pptx");
  const calls = [];
  const client = reportClient({
    patch: async (...args) => { calls.push(args); return { data: { display_name: "renamed" } }; },
    get: async (...args) => { calls.push(args); return { headers: { "content-type": SOURCE_MIME }, data: new Blob([new Uint8Array([80, 75, 3, 4])]) }; }
  });
  await client.rename(identifier, "renamed", "signal");
  assert.deepEqual(calls[0].slice(0, 2), [`/api/report-presentations/${identifier}`, { display_name: "renamed" }]);
  await client.download(identifier, "signal", true);
  assert.equal(calls[1][0], `/api/report-presentations/${identifier}/source`);
  await assert.rejects(validatePresentationDownload({ headers: { "content-type": REPORT_MIME }, data: new Blob(["PKxx"]) }, true));
});

test("drop zone rejects folders and multiple files and never bypasses file limits", () => {
  const file = { name: "report.docx", size: 20 };
  assert.equal(droppedReportFile({ files: [file] }).file, file);
  assert.ok(droppedReportFile({ files: [file, file] }).error);
  assert.ok(droppedReportFile({ files: [], items: [{ webkitGetAsEntry: () => ({ isDirectory: true }) }] }).error);
  assert.ok(droppedReportFile({ files: [{ name: "bad.txt", size: 1 }] }).error);
  assert.ok(droppedReportFile({ files: [{ name: "large.docx", size: 21 * 1024 ** 2 }] }).error);
});

test("cancelled jobs have no conversion error and output names are independent", async () => {
  assert.equal(reportJobError({ status: "cancelled", error_code: "cancel_requested" }), null);
  assert.ok(reportJobError({ status: "failed", error_code: "conversion_timeout" }));
  assert.equal(reportDownloadName({ original_filename: "source.docx", output_filename: "簡報.pptx" }), "簡報.pptx");
  assert.equal(reportDownloadName({ original_filename: "source.docx", output_filename: "簡報.pptx" }, true), "source.docx");
  for (const value of ["", "../file", "bad/name", "bad\\name", "a\nb", "x".repeat(181)]) assert.ok(!validOutputName(value));
  assert.ok(validOutputName("年度 簡報"));
  const calls = [];
  const client = reportClient({ patch: async (...args) => { calls.push(args); return { data: {} }; } });
  await client.renameOutput(identifier, "簡報", "signal");
  assert.deepEqual(calls[0].slice(0, 2), [`/api/report-presentations/${identifier}/output-name`, { output_filename: "簡報" }]);
});

test("automatic PDF polling and names preserve independent original/presentation exports", async () => {
  const job = { status: "completed", pdf_enabled: true, original_filename: "原文件.docx", output_filename: "自訂簡報.pptx",
    pdf_exports: { source: { state: "ready" }, presentation: { state: "rendering" } } };
  assert.equal(pdfDownloadName(job, "source"), "原文件_doc.pdf");
  assert.equal(pdfDownloadName(job, "presentation"), "自訂簡報_ppt.pdf");
  assert.ok(reportStillUpdating(job));
  assert.ok(!reportStillUpdating({ ...job, pdf_enabled: false }));
  assert.ok(!reportStillUpdating({ ...job, pdf_exports: { source: { state: "ready" }, presentation: { state: "failed" } } }));
  const client = reportClient({ get: async () => ({ headers: { "content-type": "application/pdf" }, data: new Blob(["%PDF-probe"]) }) });
  assert.equal(await (await client.pdf(identifier, "source")).text(), "%PDF-probe");
  await assert.rejects(client.pdf(identifier, "wrong"));
});

test("PDF backing canvas respects pixel and dimension limits at every device ratio", () => {
  assert.deepEqual(pdfPreviewCanvasSize({ width: 2000, height: 3000 }, 1), { width: 2000, height: 3000, ratio: 1 });
  assert.deepEqual(pdfPreviewCanvasSize({ width: 2000, height: 1000 }, 2), { width: 4000, height: 2000, ratio: 2 });
  assert.deepEqual(pdfPreviewCanvasSize({ width: 6000, height: 10 }, 2), { width: 12000, height: 20, ratio: 2 });
  for (const viewport of [{ width: 2000, height: 3000 }, { width: 7000, height: 1000 }, { width: 7000, height: 100 }]) {
    for (const deviceRatio of [1, 1.25, 1.5, 2, 3]) {
      const size = pdfPreviewCanvasSize(viewport, deviceRatio);
      assert.ok(size.width > 0 && size.width <= 12000);
      assert.ok(size.height > 0 && size.height <= 12000);
      assert.ok(size.width * size.height <= 8000000);
      assert.ok(size.ratio > 0 && size.ratio <= Math.min(deviceRatio, 2));
      assert.equal(size.width, Math.floor(viewport.width * size.ratio));
      assert.equal(size.height, Math.floor(viewport.height * size.ratio));
    }
  }
  assert.ok(pdfPreviewCanvasSize({ width: 2000, height: 3000 }, 2).ratio < 2);
  assert.equal(pdfPreviewCanvasSize({ width: 7000, height: 100 }, 2).width, 12000);
});

test("PDF canvas rejects invalid or oversized dimensions before allocation", () => {
  for (const viewport of [
    { width: 0, height: 1 }, { width: -1, height: 1 }, { width: NaN, height: 1 },
    { width: 1, height: Infinity }, { width: 1, height: 0.1 },
    { width: 12001, height: 1 }, { width: 1, height: 12001 }, { width: 2000, height: 4001 }
  ]) assert.throws(() => pdfPreviewCanvasSize(viewport, 1));
  for (const ratio of [0, -1, NaN, Infinity]) assert.throws(() => pdfPreviewCanvasSize({ width: 100, height: 100 }, ratio));
});