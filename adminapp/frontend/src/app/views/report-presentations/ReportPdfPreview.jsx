import { useEffect, useRef, useState } from "react";
import { Alert, Box, Button, CircularProgress, IconButton, MenuItem, Select, Stack, Tab, Tabs, TextField, Tooltip, Typography } from "@mui/material";
import ChevronLeftIcon from "@mui/icons-material/ChevronLeft";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ZoomInIcon from "@mui/icons-material/ZoomIn";
import ZoomOutIcon from "@mui/icons-material/ZoomOut";
import FitScreenIcon from "@mui/icons-material/FitScreen";
import FullscreenIcon from "@mui/icons-material/Fullscreen";
import DownloadIcon from "@mui/icons-material/Download";
import RefreshIcon from "@mui/icons-material/Refresh";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { pdfPreviewCanvasSize, reportClient, reportMessage } from "./reportPresentation";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
const api = reportClient();
const fonts = import.meta.glob("/node_modules/pdfjs-dist/standard_fonts/*", { eager: true, query: "?url", import: "default" });
const cmaps = import.meta.glob("/node_modules/pdfjs-dist/cmaps/*", { eager: true, query: "?url", import: "default" });

class LocalFonts {
  async fetch({ filename }) {
    const url = fonts["/node_modules/pdfjs-dist/standard_fonts/" + filename];
    if (!url) throw new Error("Local font unavailable");
    const response = await fetch(url);
    if (!response.ok) throw new Error("Local font unavailable");
    return new Uint8Array(await response.arrayBuffer());
  }
}

class LocalCMaps {
  async fetch({ name }) {
    const url = cmaps["/node_modules/pdfjs-dist/cmaps/" + name + ".bcmap"];
    if (!url) throw new Error("Local CMap unavailable");
    const response = await fetch(url);
    if (!response.ok) throw new Error("Local CMap unavailable");
    return { cMapData: new Uint8Array(await response.arrayBuffer()), compressionType: 1 };
  }
}

function PdfDocumentPreview({ job, expired, busy, onDownload, onRetry, kind, active, onFullscreen }) {
  const [opened, setOpened] = useState(active);
  const [document, setDocument] = useState(null);
  const [pageNumber, setPageNumber] = useState(1);
  const [zoom, setZoom] = useState(1);
  const [width, setWidth] = useState(600);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const canvas = useRef(null);
  const frame = useRef(null);
  const exportState = job.pdf_exports?.[kind];
  const ready = exportState?.state === "ready" && !expired;

  useEffect(() => {
    if (active) setOpened(true);
  }, [active]);

  useEffect(() => {
    const observer = new ResizeObserver(entries => {
      if (entries[0].contentRect.width > 0) setWidth(Math.max(120, Math.floor(entries[0].contentRect.width - 24)));
    });
    observer.observe(frame.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let task;
    let mounted = true;
    setDocument(null);
    setPageNumber(1);
    setError("");
    setLoading(false);
    if (!ready || !opened) return () => controller.abort();
    setLoading(true);
    api.pdf(job.job_id, kind, controller.signal).then(async blob => {
      const bytes = new Uint8Array(await blob.arrayBuffer());
      if (!mounted) return;
      task = pdfjs.getDocument({ data: bytes, isEvalSupported: false,
        enableXfa: false, useSystemFonts: false, StandardFontDataFactory: LocalFonts, CMapReaderFactory: LocalCMaps,
        useWorkerFetch: false, stopAtErrors: true });
      const value = await task.promise;
      if (mounted) setDocument(value);
    }).catch(failure => {
      if (mounted && !controller.signal.aborted) setError(failure.response
        ? reportMessage(failure) : "PDF 預覽載入失敗，請重新載入預覽；PDF 仍可下載。");
    })
      .finally(() => { if (mounted) setLoading(false); });
    return () => { mounted = false; controller.abort(); task?.destroy(); };
  }, [job.job_id, kind, ready, reload, opened]);

  useEffect(() => {
    if (!active || !document || !canvas.current) return;
    let rendering = true;
    let render;
    document.getPage(pageNumber).then(page => {
      if (!rendering || !canvas.current) return;
      const initial = page.getViewport({ scale: 1 });
      const scale = Math.min(4, width / initial.width * zoom);
      const viewport = page.getViewport({ scale });
      const size = pdfPreviewCanvasSize(viewport, globalThis.devicePixelRatio ?? 1);
      const target = canvas.current;
      target.width = size.width;
      target.height = size.height;
      target.style.width = viewport.width + "px";
      target.style.height = viewport.height + "px";
      render = page.render({ canvasContext: target.getContext("2d"), viewport,
        transform: size.ratio === 1 ? null : [size.ratio, 0, 0, size.ratio, 0, 0], annotationMode: 0 });
      return render.promise;
    }).catch(failure => { if (rendering && failure.name !== "RenderingCancelledException") setError("PDF 頁面無法顯示，原文件與簡報仍可下載。"); });
    return () => { rendering = false; render?.cancel(); };
  }, [active, document, pageNumber, width, zoom]);

  function tool(title, icon, action, disabled = false) {
    return <Tooltip title={title}><span><IconButton aria-label={title} onClick={action} disabled={disabled} size="small">{icon}</IconButton></span></Tooltip>;
  }

  return (
    <Box role="tabpanel" id={`pdf-panel-${kind}`} aria-labelledby={`pdf-tab-${kind}`} hidden={!active} sx={{ minWidth: 0 }}>
      {expired ? <Alert severity="info">文件已到期，無法預覽或下載 PDF。</Alert> : !job.pdf_enabled && !ready ? <Alert severity="info">PDF 轉換服務尚未啟用，原文件與簡報仍可下載。</Alert> : exportState?.state === "failed" ? (
        <Alert severity="warning" action={<Button size="small" startIcon={<RefreshIcon />} disabled={Boolean(busy) || !job.pdf_enabled || job.service_mode !== "active"} onClick={() => onRetry(kind)}>重試</Button>}>{reportMessage({ code: exportState.code })}</Alert>
      ) : !ready ? <Stack direction="row" spacing={1} alignItems="center" sx={{ minHeight: 72 }}><CircularProgress size={18} /><Typography>{exportState?.state === "rendering" ? "PDF 轉換中" : "PDF 排隊中"}</Typography></Stack> : null}
      {ready && <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap" sx={{ py: 1 }}>
        {tool("上一頁", <ChevronLeftIcon />, () => setPageNumber(value => value - 1), !document || pageNumber <= 1)}
        <TextField type="number" size="small" value={pageNumber} label="頁碼" inputProps={{ min: 1, max: document?.numPages || 1, "aria-label": "預覽頁碼" }} onChange={event => { const value = Number(event.target.value); if (document && value >= 1 && value <= document.numPages) setPageNumber(value); }} sx={{ width: 80 }} />
        <Typography variant="caption">/ {document?.numPages || exportState.pages || "--"}</Typography>
        {tool("下一頁", <ChevronRightIcon />, () => setPageNumber(value => value + 1), !document || pageNumber >= document.numPages)}
        {tool("縮小", <ZoomOutIcon />, () => setZoom(value => Math.max(0.5, value - 0.25)), zoom <= 0.5)}
        {tool("放大", <ZoomInIcon />, () => setZoom(value => Math.min(2, value + 0.25)), zoom >= 2)}
        {tool("符合寬度", <FitScreenIcon />, () => setZoom(1))}
        <Select size="small" value={zoom} onChange={event => setZoom(Number(event.target.value))} inputProps={{ "aria-label": "預覽縮放" }} MenuProps={{ container: () => frame.current?.parentElement }}>
          {[0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map(value => <MenuItem key={value} value={value}>{Math.round(value * 100)}%</MenuItem>)}
        </Select>
        {tool("全螢幕預覽", <FullscreenIcon />, onFullscreen)}
        <Button startIcon={<DownloadIcon />} disabled={Boolean(busy)} onClick={() => onDownload(kind)}>下載{kind === "source" ? "原文件" : "簡報"} PDF</Button>
      </Stack>}
      {loading && <CircularProgress size={24} aria-label="載入 PDF 預覽" />}
      {error && <Alert severity="warning" sx={{ my: 1 }} action={<Button size="small" startIcon={<RefreshIcon />} onClick={() => setReload(value => value + 1)}>重新載入預覽</Button>}>{error}</Alert>}
      <Box ref={frame} sx={{ width: "100%", minWidth: 0, height: { xs: "60dvh", md: "calc(100dvh - 310px)" }, minHeight: 240, overflow: "auto", bgcolor: "grey.100", p: ready ? 1.5 : 0 }}>
        {ready && document && <canvas ref={canvas} aria-label={kind === "source" ? "原文件 PDF 預覽" : "簡報 PDF 預覽"} style={{ display: "block", margin: "0 auto", background: "white" }} />}
      </Box>
    </Box>
  );
}

export default function ReportPdfPreview(props) {
  const [kind, setKind] = useState("presentation");
  const viewer = useRef(null);
  function fullscreen() {
    if (globalThis.document.fullscreenElement) globalThis.document.exitFullscreen();
    else viewer.current?.requestFullscreen?.();
  }
  return (
    <Box ref={viewer} component="section" aria-label="文件預覽" sx={{ position: { md: "sticky" }, top: { md: 80 }, minWidth: 0,
      borderTop: { xs: "1px solid", md: 0 }, borderLeft: { md: "1px solid" }, borderColor: "divider",
      pt: { xs: 2, md: 0 }, pl: { md: 3 }, bgcolor: "background.paper", "&:fullscreen": { overflow: "auto", p: 2 } }}>
      <Typography component="h3" variant="subtitle1" sx={{ fontWeight: 600 }}>文件預覽</Typography>
      <Tabs value={kind} onChange={(_, value) => setKind(value)} aria-label="預覽文件類型" sx={{ mb: 1 }}>
        <Tab id="pdf-tab-presentation" aria-controls="pdf-panel-presentation" value="presentation" label="簡報 PPTX" />
        <Tab id="pdf-tab-source" aria-controls="pdf-panel-source" value="source" label="原始 DOCX" />
      </Tabs>
      {['presentation', 'source'].map(value => <PdfDocumentPreview key={value} {...props} kind={value} active={kind === value} onFullscreen={fullscreen} />)}
    </Box>
  );
}