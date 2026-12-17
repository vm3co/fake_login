import axios from "axios";

export const REPORT_API = "/api/report-presentations";
export const REPORT_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation";
export const SOURCE_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
export const SESSION_PREFIX = "report-presentations:";
export const ACTIVE_STATES = new Set(["queued", "running", "awaiting_confirmation"]);
const IDENTIFIER = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function canUseReports(user) {
  return ["admin", "user", "customer"].includes(user?.user_type);
}

export function reportSessionKey(user) {
  if (!canUseReports(user)) return null;
  const identity = user.user_type === "customer" ? user.customer_uuid : user.acct_uuid;
  return identity ? SESSION_PREFIX + JSON.stringify([user.user_type, identity]) : null;
}

export function clearReportSession(storage = globalThis.sessionStorage) {
  try {
    for (const key of Object.keys(storage)) {
      if (key.startsWith(SESSION_PREFIX)) storage.removeItem(key);
    }
  } catch {
    return;
  }
}

export function readReportJobs(key, storage = globalThis.sessionStorage) {
  try {
    const jobs = JSON.parse(storage.getItem(key));
    return key && Array.isArray(jobs) ? [...new Set(jobs.filter(isJobId))].slice(0, 10) : [];
  } catch {
    return [];
  }
}

export function saveReportJobs(key, jobs, storage = globalThis.sessionStorage) {
  try {
    if (key) storage.setItem(key, JSON.stringify([...new Set(jobs.filter(isJobId))].slice(0, 10)));
  } catch {
    return false;
  }
  return Boolean(key);
}

export function isJobId(value) {
  return typeof value === "string" && IDENTIFIER.test(value);
}

export function validateReportFile(file) {
  if (!file || !/\.docx$/i.test(file.name)) return "請選擇 DOCX 文件。";
  if (!file.size) return "文件是空的，請重新選擇。";
  if (file.size > 20 * 1024 ** 2) return "文件超過 20 MiB 上限。";
  return null;
}

export function droppedReportFile(transfer) {
  const items = Array.from(transfer.items || []);
  if (items.some(item => item.webkitGetAsEntry?.()?.isDirectory)) return { error: "不能上傳資料夾，請選擇單一 DOCX 文件。" };
  const files = Array.from(transfer.files || []);
  if (files.length !== 1 || items.some(item => item.kind !== "file")) return { error: "一次只能選擇一份 DOCX 文件。" };
  return { file: files[0], error: validateReportFile(files[0]) };
}

export function reportMessage(error) {
  const code = error?.response?.data?.detail || error?.code;
  const messages = {
    report_feature_disabled: "報告轉簡報功能尚未啟用。",
    report_not_accepting: "報告轉簡報暫停接收新工作及缺漏確認，既有簡報仍可於期限內下載。",
    report_not_found: "找不到這份工作，或目前帳號無法存取。",
    report_presentation_forbidden: "目前帳號無法使用報告轉簡報。",
    resource_limit: "文件超過處理限制，請調整後重新上傳。",
    pending_limit: "已有兩份未完成工作，請先完成或取消其中一份。",
    storage_capacity: "暫存空間不足，請稍後再試。",
    confirmation_expired: "缺漏確認已到期，請重新上傳。",
    artifact_unavailable: "簡報尚不可下載，或已到期。",
    missing_confirmation_required: "確認內容已改變，請重新取得工作狀態。",
    unsupported_document: "文件格式不支援，請使用有效的 DOCX 文件。",
    encrypted_document: "無法處理加密文件。",
    corrupt_document: "文件已損壞，請檢查後重新上傳。",
    text_overflow: "來源文字超出版面可容納範圍，請調整文件。",
    conversion_timeout: "轉換超時，請檢查文件後重新上傳。",
    source_integrity: "來源文件完整性檢查失敗，請重新上傳。",
    confirmation_changed: "重新解析結果已變更，請重新上傳並確認。",
    download_invalid: "下載內容不是有效的 Office 文件，未儲存檔案。",
    invalid_report_name: "工作名稱須為 1 至 200 個字，且不能包含換行或控制字元。",
    invalid_output_filename: "簡報檔名須為 1 至 180 個字，且不能包含路徑或特殊符號。",
    report_pdf_disabled: "PDF 轉換服務目前無法使用，原文件與簡報仍可下載。",
    pdf_timeout: "PDF 轉換超時，可重試；原簡報不受影響。",
    pdf_conversion_failed: "PDF 轉換失敗，可重試；原簡報不受影響。",
    pdf_output_limit: "PDF 超過處理上限，原文件與簡報仍可下載。",
    source_unavailable: "原文件已不存在，無法產生這份 PDF。",
    invalid_pdf: "PDF 完整性檢查未通過，未提供預覽。"
  };
  if (error?.response?.status === 401) return "登入已過期，請重新登入。";
  return messages[code] || "暫時無法完成操作，請稍後重新整理工作狀態。";
}

export function reportStateLabel(job) {
  if (!job) return "等待取得狀態";
  if (job.status === "queued") return job.queue_position > 0
    ? `等待第 ${job.queue_position} 件，前方 ${job.ahead_count ?? job.queue_position - 1} 件` : "排隊中";
  if (job.status === "running") return ({ parsing: "解析文件中", generating: "生成簡報中", publishing: "驗證與發布中" })[job.stage] || "處理中";
  return ({ awaiting_confirmation: "等待確認缺漏", completed: "轉換完成", failed: "轉換失敗", cancelled: "已取消", expired: "已到期", missing: "成品已失效" })[job.status] || "狀態暫不可用";
}

export function reportJobLabel(job) {
  if (job?.original_filename && (!job.display_name || job.display_name === job.original_filename)) return job.original_filename.replace(/\.docx$/i, "");
  return job?.display_name || "舊工作（未記錄文件名）";
}

export function validReportName(value) {
  return value.trim().length > 0 && value.trim().length <= 200 &&
    !Array.from(value).some(character => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127);
}

export function reportDownloadName(job, source = false) {
  const name = ((!source && job?.output_filename) || job?.original_filename || "report.docx").replaceAll("\\", "/").split("/").at(-1)
    .split("").map(character => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127 ? "_" : character).join("")
    .replace(/[<>:"|?*]/g, "_");
  return name.replace(source ? /\.docx$/i : /\.(docx|pptx)$/i, "") + (source ? ".docx" : ".pptx");
}

export function validOutputName(value) {
  return validReportName(value) && value.trim().length <= 180 && !/[\\/<>:"|?*]/.test(value) && Boolean(value.trim().replace(/^[. ]+|[. ]+$/g, ""));
}

export function reportJobError(job) {
  return job?.error_code && job.status !== "cancelled" ? reportMessage({ code: job.error_code }) : null;
}

export function pdfDownloadName(job, kind) {
  return reportDownloadName(job, kind === "source").replace(/\.(docx|pptx)$/i, kind === "source" ? "_doc.pdf" : "_ppt.pdf");
}

export function pdfPreviewCanvasSize(viewport, deviceRatio = 1) {
  const { width, height } = viewport;
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0 ||
      width > 12000 || height > 12000 || width * height > 8000000 ||
      !Number.isFinite(deviceRatio) || deviceRatio <= 0) throw new Error("Preview dimensions exceed limits");
  const ratio = Math.min(deviceRatio, 2, 12000 / width, 12000 / height, Math.sqrt(8000000 / (width * height)));
  const size = { width: Math.floor(width * ratio), height: Math.floor(height * ratio), ratio };
  if (size.width < 1 || size.height < 1 || size.width > 12000 || size.height > 12000 ||
      size.width * size.height > 8000000) throw new Error("Preview dimensions exceed limits");
  return size;
}

export function reportStillUpdating(job) {
  return ACTIVE_STATES.has(job?.status) || (job?.status === "completed" && job.pdf_enabled &&
    (!Object.keys(job.pdf_exports || {}).length || Object.values(job.pdf_exports).some(value => ["queued", "rendering"].includes(value.state))));
}

export async function validatePresentationDownload(response, source = false) {
  const type = response.headers?.["content-type"]?.split(";")[0].trim();
  const blob = response.data;
  if (type !== (source ? SOURCE_MIME : REPORT_MIME) || !(blob instanceof Blob) || blob.size < 4) throw Object.assign(new Error(), { code: "download_invalid" });
  const signature = new Uint8Array(await blob.slice(0, 4).arrayBuffer());
  if (!signature.every((value, index) => value === [80, 75, 3, 4][index])) throw Object.assign(new Error(), { code: "download_invalid" });
  return blob;
}

export function reportClient(client = axios) {
  const path = (identifier, action = "") => {
    if (!isJobId(identifier)) throw new Error("invalid_job_id");
    return `${REPORT_API}/${identifier}${action}`;
  };
  return {
    async upload(file, signal) {
      const body = new FormData();
      body.append("file", file);
      const { data } = await client.post(REPORT_API, body, { signal });
      if (!isJobId(data.job_id)) throw new Error("invalid_job_id");
      return data;
    },
    async status(identifier, signal) {
      return (await client.get(path(identifier), { signal })).data;
    },
    async confirm(job, signal) {
      return (await client.post(path(job.job_id, "/confirm"), {
        source_sha256: job.source_sha256, parse_revision: job.parse_revision,
        missing_items: job.missing_items, accepted: true
      }, { signal })).data;
    },
    async cancel(identifier, signal) {
      return (await client.post(path(identifier, "/cancel"), null, { signal })).data;
    },
    async rename(identifier, name, signal) {
      return (await client.patch(path(identifier), { display_name: name }, { signal })).data;
    },
    async renameOutput(identifier, name, signal) {
      return (await client.patch(path(identifier, "/output-name"), { output_filename: name }, { signal })).data;
    },
    async pdf(identifier, kind, signal) {
      if (!["source", "presentation"].includes(kind)) throw new Error("invalid_pdf_kind");
      const response = await client.get(path(identifier, "/pdf/" + kind), { responseType: "blob", signal });
      if (response.headers?.["content-type"]?.split(";")[0] !== "application/pdf" || !(response.data instanceof Blob) ||
          await response.data.slice(0, 5).text() !== "%PDF-") throw Object.assign(new Error(), { code: "invalid_pdf" });
      return response.data;
    },
    async retryPdf(identifier, kind, signal) {
      return (await client.post(path(identifier, "/pdf/" + kind + "/retry"), null, { signal })).data;
    },
    async download(identifier, signal, source = false) {
      try {
        return await validatePresentationDownload(await client.get(path(identifier, source ? "/source" : "/download"), { responseType: "blob", signal }), source);
      } catch (error) {
        if (error.response?.data instanceof Blob && error.response.data.size < 65536) {
          try { error.response.data = JSON.parse(await error.response.data.text()); } catch { throw error; }
        }
        throw error;
      }
    }
  };
}