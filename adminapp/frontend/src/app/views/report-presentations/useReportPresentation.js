import { useEffect, useRef, useState } from "react";
import { ACTIVE_STATES, pdfDownloadName, readReportJobs, reportClient, reportDownloadName, reportMessage, reportStillUpdating, saveReportJobs } from "./reportPresentation";

const api = reportClient();

export default function useReportPresentation(sessionKey, onUnauthorized) {
  const [ids, setIds] = useState(() => readReportJobs(sessionKey));
  const [selected, setSelected] = useState(() => readReportJobs(sessionKey)[0] || "");
  const [job, setJob] = useState(null);
  const [jobs, setJobs] = useState({});
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [uncertain, setUncertain] = useState(false);
  const [busy, setBusy] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [expired, setExpired] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const alive = useRef(false);
  const operation = useRef(null);
  const polling = useRef(null);
  const unknownCancellation = useRef(false);
  const unauthorized = useRef(onUnauthorized);
  unauthorized.current = onUnauthorized;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      operation.current?.abort();
      polling.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    for (const identifier of ids) {
      api.status(identifier, controller.signal).then(value => {
        if (!controller.signal.aborted) setJobs(previous => ({ ...previous, [value.job_id]: value }));
      }).catch(() => {});
    }
    return () => controller.abort();
  }, [ids, refresh]);

  useEffect(() => {
    setJob(previous => previous?.job_id === selected ? previous : null);
    setError("");
    setExpired(false);
    if (!selected) return;
    const controller = new AbortController();
    polling.current = controller;
    let timer;
    async function poll() {
      try {
        const value = await api.status(selected, controller.signal);
        if (controller.signal.aborted) return;
        setJob(value);
        setJobs(previous => ({ ...previous, [value.job_id]: value }));
        setError("");
        if (unknownCancellation.current && ["cancelled", "completed"].includes(value.status)) {
          unknownCancellation.current = false;
          setActionError("");
          setUncertain(false);
        }
        if (!ACTIVE_STATES.has(value.status)) setCancelRequested(false);
        if (reportStillUpdating(value)) timer = setTimeout(poll, 2000);
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (failure.response?.status === 401) unauthorized.current();
        setError(reportMessage(failure));
      }
    }
    poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [selected, refresh]);

  useEffect(() => {
    const deadline = job?.status === "awaiting_confirmation" ? job.confirmation_expires_at : job?.expires_at;
    setExpired(false);
    if (!deadline) return;
    const remaining = Date.parse(deadline) - Date.now();
    if (!Number.isFinite(remaining)) return;
    if (remaining <= 0) { setExpired(true); return; }
    const timer = setTimeout(() => setExpired(true), Math.min(remaining, 2147483647));
    return () => clearTimeout(timer);
  }, [job]);

  function choose(identifier) {
    if (operation.current) return;
    setSelected(identifier);
    setActionError("");
    setUncertain(false);
    setCancelRequested(false);
    unknownCancellation.current = false;
    setRefresh(value => value + 1);
  }

  async function act(name, run) {
    if (operation.current) return false;
    const controller = new AbortController();
    operation.current = controller;
    polling.current?.abort();
    setBusy(name);
    setActionError("");
    setUncertain(false);
    unknownCancellation.current = false;
    try {
      await run(controller.signal);
      return true;
    } catch (failure) {
      if (!alive.current || controller.signal.aborted) return;
      if (failure.response?.status === 401) unauthorized.current();
      const unknown = ["upload", "cancel"].includes(name) && (!failure.response || failure.response.status >= 500) && !["report_feature_disabled", "report_not_accepting"].includes(failure.response?.data?.detail);
      unknownCancellation.current = name === "cancel" && unknown;
      setUncertain(unknown);
      setActionError(unknown ? name === "cancel" ? "取消請求未獲確認，正在重新查詢工作狀態；未自動重送取消。" : "連線中斷或伺服器未回覆，無法確認工作是否已建立；未自動重新上傳。" : reportMessage(failure));
      return false;
    } finally {
      if (operation.current === controller) operation.current = null;
      if (alive.current) {
        setBusy("");
        setRefresh(value => value + 1);
      }
    }
  }

  async function upload(file) {
    return act("upload", async signal => {
      const result = await api.upload(file, signal);
      if (!alive.current || signal.aborted) return;
      const next = [result.job_id, ...ids.filter(identifier => identifier !== result.job_id)].slice(0, 10);
      saveReportJobs(sessionKey, next);
      setIds(next);
      setCancelRequested(false);
      setSelected(result.job_id);
      setRefresh(value => value + 1);
    });
  }

  async function confirm() {
    if (!job || expired) return;
    return act("confirm", signal => api.confirm(job, signal));
  }

  async function cancel() {
    if (!job) return;
    return act("cancel", async signal => {
      const result = await api.cancel(selected, signal);
      if (!signal.aborted && alive.current) {
        setCancelRequested(result.status === "cancel_requested");
        if (result.status !== "cancel_requested") setJob(previous => ({ ...previous, status: result.status === "ready" ? "completed" : result.status }));
      }
    });
  }

  async function rename(name) {
    if (!job) return;
    return act("rename", async signal => {
      const value = await api.rename(selected, name, signal);
      if (!alive.current || signal.aborted) return;
      setJob(previous => ({ ...previous, display_name: value.display_name }));
      setJobs(previous => ({ ...previous, [selected]: { ...previous[selected], display_name: value.display_name } }));
    });
  }

  async function renameOutput(name) {
    if (!job) return false;
    return act("output-name", async signal => {
      const value = await api.renameOutput(selected, name, signal);
      if (!alive.current || signal.aborted) return;
      setJob(previous => ({ ...previous, output_filename: value.output_filename }));
      setJobs(previous => ({ ...previous, [selected]: { ...previous[selected], output_filename: value.output_filename } }));
    });
  }

  async function download(source = false) {
    if (!(source ? job?.source_downloadable : job?.downloadable) || expired) return;
    return act(source ? "source" : "download", async signal => {
      const blob = await api.download(selected, signal, source);
      if (!alive.current || signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = reportDownloadName(job, source);
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  async function downloadPdf(kind) {
    if (expired || job?.pdf_exports?.[kind]?.state !== "ready") return false;
    return act("pdf-download", async signal => {
      const blob = await api.pdf(selected, kind, signal);
      if (!alive.current || signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = pdfDownloadName(job, kind);
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  async function retryPdf(kind) {
    if (expired || !job) return false;
    return act("pdf-retry", signal => api.retryPdf(selected, kind, signal));
  }

  return { ids, jobs, selected, job, busy, error: actionError || error, uncertain, expired, cancelRequested,
    choose, upload, confirm, cancel, rename, renameOutput, download, downloadPdf, retryPdf, refresh: () => { if (!operation.current) setRefresh(value => value + 1); } };
}