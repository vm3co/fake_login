import { useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Alert, Box, Button, CircularProgress, Divider, FormControl, InputLabel, MenuItem,
  Select, Stack, Tooltip, Typography, IconButton, List, ListItem, ListItemText, TextField
} from "@mui/material";
import UploadFileIcon from "@mui/icons-material/UploadFile";
import DownloadIcon from "@mui/icons-material/Download";
import RefreshIcon from "@mui/icons-material/Refresh";
import CancelIcon from "@mui/icons-material/Cancel";
import TaskAltIcon from "@mui/icons-material/TaskAlt";
import DescriptionIcon from "@mui/icons-material/Description";
import SaveIcon from "@mui/icons-material/Save";
import { visuallyHidden } from "@mui/utils";
import useAuth from "app/hooks/useAuth";
import { ACTIVE_STATES, canUseReports, reportJobLabel, reportMessage, reportSessionKey, reportStateLabel, validateReportFile, validReportName } from "./reportPresentation";
import useReportPresentation from "./useReportPresentation";

const labels = {
  customer_name: "客戶名稱", project_name: "專案名稱", doc_name: "文件名稱",
  start_date: "開始日期", end_date: "結束日期", mtmpl_count: "測試信件數量",
  person_count: "受測人數", total_mail_count: "總信件數", mail_rows: "測試郵件清單",
  percentage: "百分比", numerator: "分子", denominator: "分母",
  access: "信件開啟", click: "連結點選", file: "附件開啟"
};
const reasons = {
  empty: "內容空白", not_found: "未找到來源", placeholder: "尚未填寫", ambiguous: "無法唯一判定來源",
  unsupported: "無法擷取此物件", unsupported_object: "不支援的物件", missing_header: "缺少欄位標題",
  external_image: "圖片為外部連結", unsupported_image: "圖片格式不支援",
  ambiguous_structure: "來源結構無法唯一判定", unsupported_structure: "無法擷取來源結構", empty_row: "資料列空白"
};

function targetLabel(target) {
  if (labels[target]) return labels[target];
  const figure = /^figures\.(\d+)$/.exec(target);
  if (figure) return `圖 ${figure[1]}`;
  const mail = /^mail\.(\d+)(?:\.(\d+))?$/.exec(target);
  if (mail) return `郵件清單第 ${Number(mail[1]) + 1} 筆${mail[2] ? ` / ${["郵件", "郵件種類", "郵件主題", "寄件者", "附件"][Number(mail[2])] || "欄位"}` : ""}`;
  return target.split(".").map(part => labels[part] || ({ people_rates: "人數比例", message_rates: "次數比例" })[part] || part).join(" / ");
}

function dateLabel(value) {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("zh-TW", { hour12: false }) : "--";
}

function JobNameField({ job, busy, onRename }) {
  const [name, setName] = useState(job.display_name || job.original_filename || "");
  const invalid = !validReportName(name);
  return (
    <Box component="form" onSubmit={event => { event.preventDefault(); if (!invalid && !busy) onRename(name.trim()); }} sx={{ display: "flex", gap: 1, alignItems: "flex-start", mb: 2, minWidth: 0 }}>
      <TextField label="工作名稱" size="small" fullWidth value={name} onChange={event => setName(event.target.value)} disabled={Boolean(busy)} inputProps={{ maxLength: 200 }} error={Boolean(name) && invalid} />
      <Tooltip title="儲存工作名稱"><span><IconButton type="submit" aria-label="儲存工作名稱" disabled={Boolean(busy) || invalid || name.trim() === job.display_name}><SaveIcon /></IconButton></span></Tooltip>
    </Box>
  );
}

function ReportWorkspace({ sessionKey, onUnauthorized }) {
  const state = useReportPresentation(sessionKey, onUnauthorized);
  const [file, setFile] = useState(null);
  const [fileError, setFileError] = useState("");
  const { job, busy, expired } = state;
  const working = ACTIVE_STATES.has(job?.status);
  const waiting = job?.status === "awaiting_confirmation";
  const paused = ["drain", "readonly"].includes(job?.service_mode);

  function selectFile(event) {
    const chosen = event.target.files?.[0];
    setFile(chosen || null);
    setFileError(chosen ? validateReportFile(chosen) || "" : "");
  }

  function submit(event) {
    event.preventDefault();
    const message = validateReportFile(file);
    setFileError(message || "");
    if (!message) state.upload(file);
  }

  return (
    <Box sx={{ maxWidth: 1200, mx: "auto", p: { xs: 2, sm: 3 }, minWidth: 0, "& *": { letterSpacing: 0 } }}>
      <Typography component="h1" variant="h5" sx={{ mb: 3, fontWeight: 600 }}>報告轉簡報</Typography>
      {paused && <Alert severity="info" sx={{ mb: 2 }}>暫停接收新工作與缺漏確認，既有簡報仍可於期限內下載。</Alert>}
      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "minmax(0, 1fr)", md: "300px minmax(0, 1fr)" }, gap: { xs: 3, md: 4 } }}>
        <Box component="form" onSubmit={submit} sx={{ minWidth: 0 }}>
          <Typography component="h2" variant="subtitle1" sx={{ fontWeight: 600, mb: 2 }}>上傳報告</Typography>
          <Box sx={{ border: "1px dashed", borderColor: fileError ? "error.main" : "divider", borderRadius: 1, p: 3, textAlign: "center" }}>
            <DescriptionIcon color="action" sx={{ fontSize: 40, mb: 1 }} />
            <Typography variant="body2" sx={{ mb: 2, overflowWrap: "anywhere" }}>{file?.name || "尚未選擇文件"}</Typography>
            {file && <Typography variant="caption" display="block" sx={{ mb: 2 }}>{(file.size / 1024 ** 2).toFixed(2)} MiB</Typography>}
            <Button component="label" tabIndex={-1} variant="outlined" startIcon={<UploadFileIcon />} disabled={Boolean(busy)} sx={{ "&:focus-within": { outline: "2px solid", outlineColor: "primary.main", outlineOffset: 2 } }}>
              選擇 DOCX
              <input type="file" accept=".docx" aria-label="選擇 DOCX 文件" style={visuallyHidden} disabled={Boolean(busy)} onChange={selectFile} />
            </Button>
            <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>DOCX / 20 MiB</Typography>
          </Box>
          {fileError && <Alert severity="error" sx={{ mt: 2 }}>{fileError}</Alert>}
          <Button fullWidth type="submit" variant="contained" startIcon={busy === "upload" ? <CircularProgress size={18} color="inherit" /> : <UploadFileIcon />} disabled={Boolean(busy) || paused || !file || Boolean(fileError)} sx={{ mt: 2 }}>
            {busy === "upload" ? "提交中" : "上傳並轉換"}
          </Button>
        </Box>

        <Box component="section" aria-label="本人轉換工作" sx={{ minWidth: 0, borderLeft: { md: "1px solid" }, borderColor: { md: "divider" }, pl: { md: 4 } }}>
          <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 2 }}>
            <Typography component="h2" variant="subtitle1" sx={{ fontWeight: 600 }}>轉換工作</Typography>
            <Tooltip title="重新整理工作狀態"><span><IconButton aria-label="重新整理工作狀態" onClick={state.refresh} disabled={Boolean(busy) || !state.selected}><RefreshIcon /></IconButton></span></Tooltip>
          </Stack>
          {state.ids.length > 0 && (
            <FormControl fullWidth size="small" sx={{ mb: 2 }}>
              <InputLabel id="report-job-label">工作</InputLabel>
              <Select labelId="report-job-label" label="工作" value={state.selected} onChange={event => state.choose(event.target.value)} disabled={Boolean(busy)} sx={{ "& .MuiSelect-select": { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }} MenuProps={{ PaperProps: { sx: { maxWidth: "calc(100vw - 32px)", "& .MuiMenuItem-root": { whiteSpace: "normal", overflowWrap: "anywhere" } } } }}>
                {state.ids.map(identifier => <MenuItem key={identifier} value={identifier}>{state.jobs[identifier] ? reportJobLabel(state.jobs[identifier]) : "讀取文件名稱中"}</MenuItem>)}
              </Select>
            </FormControl>
          )}
          {state.error && <Alert severity={state.uncertain ? "warning" : "error"} sx={{ mb: 2 }} role="alert">{state.error}</Alert>}
          {!state.selected ? <Typography color="text.secondary" variant="body2">尚無轉換工作</Typography> : !job ? (
            !state.error && <Stack direction="row" alignItems="center" spacing={1}><CircularProgress size={18} /><Typography variant="body2">讀取工作狀態中</Typography></Stack>
          ) : (
            <>
              <JobNameField key={`${job.job_id}:${job.display_name || ""}`} job={job} busy={busy} onRename={state.rename} />
              {job.original_filename && <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 2, overflowWrap: "anywhere" }}>原文件：{job.original_filename}</Typography>}
              <Stack direction="row" alignItems="center" spacing={1} sx={{ minHeight: 32, mb: 1 }} role="status" aria-live="polite">
                {working && !waiting ? <CircularProgress size={18} /> : job.status === "completed" && !expired ? <TaskAltIcon color="success" /> : null}
                <Typography sx={{ fontWeight: 600, overflowWrap: "anywhere" }}>{expired ? "已到期" : state.cancelRequested ? "取消中" : reportStateLabel(job)}</Typography>
              </Stack>
              <Typography variant="caption" color="text.secondary" display="block">建立時間：{dateLabel(job.created_at)}</Typography>
              {job.expires_at && <Typography variant="caption" color="text.secondary" display="block">下載期限：{dateLabel(job.expires_at)}</Typography>}
              {job.error_code && <Alert severity="error" sx={{ mt: 2 }}>{reportMessage({ code: job.error_code })}</Alert>}
              {job.missing_items?.length > 0 && (
                <Box sx={{ mt: 2 }}>
                  <Alert severity="warning">{waiting ? "下列項目無法擷取，是否繼續並將缺漏處留空？確認後會重新排隊。" : job.status === "completed" ? "本份簡報已依確認將下列缺漏處留空。" : "本次擷取發現下列缺漏。"}</Alert>
                  <List dense aria-label="擷取缺漏項目" sx={{ maxHeight: 280, overflowY: "auto", overflowWrap: "anywhere" }}>
                    {job.missing_items.map((item, index) => <ListItem key={`${item.target}-${index}`} disableGutters><ListItemText primary={targetLabel(item.target)} secondary={reasons[item.reason] || "無法安全擷取，將此項留空"} /></ListItem>)}
                  </List>
                  {waiting && <Typography variant="caption" color="text.secondary">確認期限：{dateLabel(job.confirmation_expires_at)}</Typography>}
                </Box>
              )}
              <Divider sx={{ my: 2 }} />
              <Stack direction="row" gap={1} flexWrap="wrap">
                {waiting && <Button variant="contained" startIcon={<TaskAltIcon />} disabled={Boolean(busy) || expired || paused} onClick={state.confirm}>{busy === "confirm" ? "確認中" : "繼續產生，缺漏留空"}</Button>}
                {working && <Button color="error" startIcon={<CancelIcon />} disabled={Boolean(busy) || state.cancelRequested} onClick={state.cancel}>取消工作</Button>}
                {job.status === "completed" && <Button variant="contained" startIcon={<DownloadIcon />} disabled={Boolean(busy) || expired || !job.downloadable} onClick={() => state.download()}>{busy === "download" ? "下載中" : "下載 PPTX"}</Button>}
                {job.status === "completed" && <Button variant="outlined" startIcon={<DownloadIcon />} disabled={Boolean(busy) || expired || !job.source_downloadable} onClick={() => state.download(true)}>{busy === "source" ? "下載中" : "下載原始 DOCX"}</Button>}
              </Stack>
            </>
          )}
        </Box>
      </Box>
    </Box>
  );
}

export default function ReportPresentationPage() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const key = reportSessionKey(user);
  function unauthorized() {
    logout();
    navigate("/session/signin", { replace: true });
  }
  if (!canUseReports(user) || !key) return <Alert severity="error">目前帳號無法使用報告轉簡報。</Alert>;
  return <ReportWorkspace key={key} sessionKey={key} onUnauthorized={unauthorized} />;
}