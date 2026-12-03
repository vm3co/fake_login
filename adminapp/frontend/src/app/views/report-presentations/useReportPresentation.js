import { useEffect, useRef, useState } from "react";
import { ACTIVE_STATES, readReportJobs, reportClient, reportDownloadName, reportMessage, saveReportJobs } from "./reportPresentation";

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
    Promise.all(ids.map(async identifier => {
      try { return await api.status(identifier, controller.signal); } catch { return null; }
    })).then(values => {
      if (controller.signal.aborted) return;
      setJobs(previous => ({ ...previous, ...Object.fromEntries(values.filter(Boolean).map(value => [value.job_id, value])) }));
    });
    return () => controller.abort();
  }, [ids, refresh]);

  useEffect(() => {
    setJob(null);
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
        if (!ACTIVE_STATES.has(value.status)) setCancelRequested(false);
        if (ACTIVE_STATES.has(value.status)) timer = setTimeout(poll, 2000);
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
    setRefresh(value => value + 1);
  }

  async function act(name, run) {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    polling.current?.abort();
    setBusy(name);
    setActionError("");
    setUncertain(false);
    try {
      await run(controller.signal);
    } catch (failure) {
      if (!alive.current || controller.signal.aborted) return;
      if (failure.response?.status === 401) unauthorized.current();
      const unknown = name === "upload" && (!failure.response || failure.response.status >= 500) && !["report_feature_disabled", "report_not_accepting"].includes(failure.response?.data?.detail);
      setUncertain(unknown);
      setActionError(unknown ? "連線中斷或伺服器未回覆，無法確認工作是否已建立；未自動重新上傳。" : reportMessage(failure));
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
      if (!signal.aborted && alive.current) setCancelRequested(result.status === "cancel_requested");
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

  return { ids, jobs, selected, job, busy, error: actionError || error, uncertain, expired, cancelRequested,
    choose, upload, confirm, cancel, rename, download, refresh: () => { if (!operation.current) setRefresh(value => value + 1); } };
}