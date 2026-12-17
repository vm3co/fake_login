import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Alert, Box, Button, CircularProgress, Divider, FormControl, InputLabel, MenuItem,
  Select, Stack, Tooltip, Typography, IconButton, List, ListItem, ListItemText, TextField, InputAdornment
} from "@mui/material";
import UploadFileIcon from "@mui/icons-material/UploadFile";
import DownloadIcon from "@mui/icons-material/Download";
import RefreshIcon from "@mui/icons-material/Refresh";
import CancelIcon from "@mui/icons-material/Cancel";
import TaskAltIcon from "@mui/icons-material/TaskAlt";
import DescriptionIcon from "@mui/icons-material/Description";
import SaveIcon from "@mui/icons-material/Save";
import EditIcon from "@mui/icons-material/Edit";
import CloseIcon from "@mui/icons-material/Close";
import AddIcon from "@mui/icons-material/Add";
import CheckIcon from "@mui/icons-material/Check";
import { visuallyHidden } from "@mui/utils";
import useAuth from "app/hooks/useAuth";
import { ACTIVE_STATES, canUseReports, droppedReportFile, reportDownloadName, reportJobError, reportJobLabel, reportSessionKey, reportStateLabel, validateReportFile, validOutputName, validReportName } from "./reportPresentation";
import useReportPresentation from "./useReportPresentation";
import ReportPdfPreview from "./ReportPdfPreview";

const labels = {
  customer_name: "客戶名稱", project_name: "專案名稱", doc_name: "文件名稱",
  start_date: "開始日期", end_date: "結束日期", mtmpl_count: "測試信件數量",
  person_count: "受測人數", total_mail_count: "總信件數", mail_rows: "測試郵件清單",
  percentage: "百分比", numerator: "分子", denominator: "分母",
  access: "信件開啟", click: "連結點選", file: "附件開啟",
  final: "結論頁：最常被開啟信件的郵件種類"
};
const reasons = {
  empty: "內容空白", not_found: "未找到來源", placeholder: "尚未填寫", ambiguous: "無法唯一判定來源",
  unsupported: "無法擷取此物件", unsupported_object: "不支援的物件", missing_header: "缺少欄位標題",
  external_image: "圖片為外部連結", unsupported_image: "圖片格式不支援",
  ambiguous_structure: "來源結構無法唯一判定", unsupported_structure: "無法擷取來源結構", empty_row: "資料列空白",
  mail_mismatch: "開啟統計表的信件與郵件清單對不上", invalid_number: "開啟統計表的數字無法辨識",
  no_opens: "沒有任何信件被開啟", category_missing: "對應的郵件種類空白", mail_rows_unavailable: "郵件清單無法擷取"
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
  const [editing, setEditing] = useState(false);
  const currentName = job.display_name || job.original_filename ? reportJobLabel(job) : "";
  const [name, setName] = useState(currentName);
  const invalid = !validReportName(name);
  if (!editing) return (
    <Stack direction="row" alignItems="center" spacing={1} sx={{ minWidth: 0, mb: 2 }}>
      <Typography component="h2" variant="h6" sx={{ overflowWrap: "anywhere", minWidth: 0 }}>{reportJobLabel(job)}</Typography>
      <Tooltip title="重新命名工作"><span><IconButton aria-label="重新命名工作" disabled={Boolean(busy)} onClick={() => setEditing(true)}><EditIcon fontSize="small" /></IconButton></span></Tooltip>
    </Stack>
  );
  return (
    <Box component="form" onSubmit={async event => { event.preventDefault(); if (!invalid && !busy && await onRename(name.trim())) setEditing(false); }} sx={{ display: "flex", gap: 0.5, alignItems: "flex-start", mb: 2, minWidth: 0 }}>
      <TextField autoFocus label="工作名稱" size="small" fullWidth value={name} onChange={event => setName(event.target.value)} disabled={Boolean(busy)} inputProps={{ maxLength: 200 }} error={Boolean(name) && invalid} />
      <Tooltip title="儲存工作名稱"><span><IconButton type="submit" aria-label="儲存工作名稱" disabled={Boolean(busy) || invalid}><CheckIcon /></IconButton></span></Tooltip>
      <Tooltip title="取消編輯"><span><IconButton aria-label="取消編輯工作名稱" disabled={Boolean(busy)} onClick={() => { setName(currentName); setEditing(false); }}><CloseIcon /></IconButton></span></Tooltip>
    </Box>
  );
}

function OutputNameField({ job, busy, onRename }) {
  const original = reportDownloadName(job).replace(/\.pptx$/i, "");
  const [name, setName] = useState(original);
  const invalid = !validOutputName(name);
  return (
    <Box component="form" onSubmit={event => { event.preventDefault(); if (!invalid && !busy) onRename(name); }} sx={{ display: "flex", gap: 1, alignItems: "flex-start", my: 2, minWidth: 0 }}>
      <TextField label="簡報檔名" size="small" fullWidth value={name} onChange={event => setName(event.target.value)} disabled={Boolean(busy)} inputProps={{ maxLength: 180 }} InputProps={{ endAdornment: <InputAdornment position="end">.pptx</InputAdornment> }} error={Boolean(name) && invalid} />
      <Tooltip title="儲存簡報檔名"><span><IconButton type="submit" aria-label="儲存簡報檔名" disabled={Boolean(busy) || invalid || name === original}><SaveIcon /></IconButton></span></Tooltip>
    </Box>
  );
}

function ReportWorkspace({ sessionKey, onUnauthorized }) {
  const state = useReportPresentation(sessionKey, onUnauthorized);
  const [file, setFile] = useState(null);
  const [fileError, setFileError] = useState("");
  const [dragging, setDragging] = useState(false);
  const input = useRef(null);
  const dragDepth = useRef(0);
  const { job, busy, expired } = state;
  const working = ACTIVE_STATES.has(job?.status);
  const waiting = job?.status === "awaiting_confirmation";
  const paused = ["drain", "readonly"].includes(job?.service_mode);
  const jobError = reportJobError(job);

  function receiveFile(chosen, error = null) {
    if (busy) return;
    setFile(chosen || null);
    setFileError(error || (chosen ? validateReportFile(chosen) || "" : ""));
  }

  function selectFile(event) {
    const files = Array.from(event.target.files || []);
    receiveFile(files.length === 1 ? files[0] : null, files.length > 1 ? "一次只能選擇一份 DOCX 文件。" : null);
    event.target.value = "";
  }

  function submit(event) {
    event.preventDefault();
    const message = validateReportFile(file);
    setFileError(message || "");
    if (!message) state.upload(file);
  }

  return (
    <Box sx={{ maxWidth: 1600, mx: "auto", p: { xs: 2, sm: 3 }, minWidth: 0, "& *": { letterSpacing: 0 } }}>
      <Typography component="h1" variant="h5" sx={{ mb: 2, fontWeight: 600 }}>報告轉簡報</Typography>
      <Stack direction={{ xs: "column", sm: "row" }} alignItems={{ sm: "center" }} spacing={1.5} sx={{ pb: 2, mb: 2, borderBottom: "1px solid", borderColor: "divider" }}>
        <FormControl size="small" sx={{ flex: 1, minWidth: 0 }}>
          <InputLabel shrink id="report-job-label">目前工作</InputLabel>
          <Select displayEmpty labelId="report-job-label" label="目前工作" value={state.selected} onChange={event => state.choose(event.target.value)} disabled={Boolean(busy)} sx={{ "& .MuiSelect-select": { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }} MenuProps={{ PaperProps: { sx: { maxWidth: "calc(100vw - 32px)", "& .MuiMenuItem-root": { whiteSpace: "normal", overflowWrap: "anywhere" } } } }}>
            <MenuItem value="">新增轉換</MenuItem>
            {state.ids.map(identifier => <MenuItem key={identifier} value={identifier}>{state.jobs[identifier] ? reportJobLabel(state.jobs[identifier]) : "讀取文件名稱中"}</MenuItem>)}
          </Select>
        </FormControl>
        <Stack direction="row" spacing={1} justifyContent="flex-end">
          <Tooltip title="重新整理工作狀態"><span><IconButton aria-label="重新整理工作狀態" onClick={state.refresh} disabled={Boolean(busy) || !state.selected}><RefreshIcon /></IconButton></span></Tooltip>
          <Button startIcon={<AddIcon />} variant="outlined" disabled={Boolean(busy)} onClick={() => { state.choose(""); receiveFile(null); }}>新增轉換</Button>
        </Stack>
      </Stack>
      {paused && <Alert severity="info" sx={{ mb: 2 }}>暫停接收新工作與缺漏確認，既有簡報仍可於期限內下載。</Alert>}
      {state.error && <Alert severity={state.uncertain ? "warning" : "error"} sx={{ mb: 2 }} role="alert">{state.error}</Alert>}
      {!state.selected ? (
        <Box component="form" onSubmit={submit} sx={{ minWidth: 0, maxWidth: 720, mx: "auto" }}>
          <Typography component="h2" variant="subtitle1" sx={{ fontWeight: 600, mb: 2 }}>上傳報告</Typography>
          <input ref={input} type="file" accept=".docx" aria-label="選擇 DOCX 文件" style={visuallyHidden} disabled={Boolean(busy)} onChange={selectFile} />
          <Box aria-label="DOCX 拖曳區" onDragEnter={event => { event.preventDefault(); if (!busy) { dragDepth.current += 1; setDragging(true); } }} onDragOver={event => { event.preventDefault(); event.dataTransfer.dropEffect = busy ? "none" : "copy"; }} onDragLeave={event => { event.preventDefault(); dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false); }} onDrop={event => { event.preventDefault(); dragDepth.current = 0; setDragging(false); if (!busy) { const result = droppedReportFile(event.dataTransfer); receiveFile(result.error ? null : result.file, result.error); } }} sx={{ border: "2px dashed", borderColor: fileError ? "error.main" : dragging ? "primary.main" : "divider", bgcolor: dragging ? "action.selected" : "transparent", borderRadius: 1, p: { xs: 3, sm: 5 }, textAlign: "center", minHeight: 220, display: "flex", flexDirection: "column", justifyContent: "center", alignItems: "center" }}>
            <DescriptionIcon color="action" sx={{ fontSize: 40, mb: 1 }} />
            <Typography variant="body2" sx={{ mb: 2, overflowWrap: "anywhere", maxWidth: "100%" }}>{file?.name || "將 DOCX 拖曳至此"}</Typography>
            {file && <Typography variant="caption" display="block" sx={{ mb: 2 }}>{(file.size / 1024 ** 2).toFixed(2)} MiB</Typography>}
            <Stack direction="row" spacing={1} alignItems="center"><Button variant="outlined" startIcon={<UploadFileIcon />} disabled={Boolean(busy)} onClick={() => input.current?.click()}>{file ? "更換 DOCX" : "選擇 DOCX"}</Button>{file && <Tooltip title="移除文件"><span><IconButton aria-label="移除文件" disabled={Boolean(busy)} onClick={() => receiveFile(null)}><CloseIcon /></IconButton></span></Tooltip>}</Stack>
            <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>DOCX / 20 MiB</Typography>
          </Box>
          {fileError && <Alert severity="error" sx={{ mt: 2 }}>{fileError}</Alert>}
          <Button fullWidth type="submit" variant="contained" startIcon={busy === "upload" ? <CircularProgress size={18} color="inherit" /> : <UploadFileIcon />} disabled={Boolean(busy) || paused || !file || Boolean(fileError)} sx={{ mt: 2 }}>
            {busy === "upload" ? "提交中" : "上傳並轉換"}
          </Button>
        </Box>
      ) : (
        <Box component="section" aria-label="本人轉換工作" sx={{ minWidth: 0 }}>
          {!job ? (
            !state.error && <Stack direction="row" alignItems="center" spacing={1}><CircularProgress size={18} /><Typography variant="body2">讀取工作狀態中</Typography></Stack>
          ) : (
            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "minmax(0, 1fr)", md: job.status === "completed" ? "minmax(260px, 320px) minmax(0, 1fr)" : "minmax(0, 1fr)" }, gap: 3, alignItems: "start" }}>
              <Box component="section" aria-label="工作內容" sx={{ minWidth: 0 }}>
              <JobNameField key={`${job.job_id}:${job.display_name || ""}`} job={job} busy={busy} onRename={state.rename} />
              {job.original_filename && <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 2, overflowWrap: "anywhere" }}>原文件：{job.original_filename}</Typography>}
              <Stack direction="row" alignItems="center" spacing={1} sx={{ minHeight: 32, mb: 1 }} role="status" aria-live="polite">
                {working && !waiting ? <CircularProgress size={18} /> : job.status === "completed" && !expired ? <TaskAltIcon color="success" /> : null}
                <Typography sx={{ fontWeight: 600, overflowWrap: "anywhere" }}>{expired ? "已到期" : state.cancelRequested ? "取消中" : reportStateLabel(job)}</Typography>
              </Stack>
              {job.status === "completed" && (
                <Box component="section" aria-label="簡報成果" sx={{ minWidth: 0, my: 2, p: 2, border: "2px solid", borderColor: "primary.main", borderRadius: 1, bgcolor: "action.hover" }}>
                  <Typography component="h3" variant="h6" sx={{ fontWeight: 700 }}>簡報成果</Typography>
                  <OutputNameField key={`${job.job_id}:${job.output_filename || ""}`} job={job} busy={busy} onRename={state.renameOutput} />
                  <Button fullWidth size="large" variant="contained" startIcon={<DownloadIcon />} disabled={Boolean(busy) || expired || !job.downloadable} onClick={() => state.download()}>{busy === "download" ? "下載中" : "下載 PPTX"}</Button>
                </Box>
              )}
              <Typography variant="caption" color="text.secondary" display="block">建立時間：{dateLabel(job.created_at)}</Typography>
              {job.expires_at && <Typography variant="caption" color="text.secondary" display="block">下載期限：{dateLabel(job.expires_at)}</Typography>}
              {jobError && <Alert severity="error" sx={{ mt: 2 }}>{jobError}</Alert>}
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
              </Stack>
              {job.status === "completed" && <Box sx={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 3 }}>
                <Box component="section" aria-label="原始文件" sx={{ minWidth: 0 }}><Typography component="h3" variant="subtitle1" sx={{ fontWeight: 600, mb: 2 }}>原始文件</Typography><Typography variant="body2" sx={{ overflowWrap: "anywhere", mb: 2 }}>{job.original_filename || "未記錄原文件名"}</Typography><Button variant="outlined" startIcon={<DownloadIcon />} disabled={Boolean(busy) || expired || !job.source_downloadable} onClick={() => state.download(true)}>{busy === "source" ? "下載中" : "下載原始 DOCX"}</Button></Box>
              </Box>}
              </Box>
              {job.status === "completed" && <ReportPdfPreview key={job.job_id} job={job} expired={expired} busy={busy} onDownload={state.downloadPdf} onRetry={state.retryPdf} />}
            </Box>
          )}
        </Box>
      )}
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