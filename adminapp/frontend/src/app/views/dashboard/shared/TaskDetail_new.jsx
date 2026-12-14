import { useState, useEffect, useRef, useCallback } from 'react';
import { detailSource, detailRequest, backupHeader, detailRows } from 'app/utils/taskDetailSource';
import { backupTime } from 'app/utils/backupList';
import axios from 'axios';
import { jwtDecode } from 'jwt-decode';
import {
  Box,
  Card,
  Typography,
  Button,
  Chip,
  Alert,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TablePagination,
  TextField,
  FormControl,
  Select,
  MenuItem,
  FormControlLabel,
  Checkbox,
  Avatar,
  IconButton,
  CircularProgress,
  Drawer,
  Accordion,
  AccordionSummary,
  AccordionDetails,
  Divider,
  Switch,
} from '@mui/material';
import { styled } from '@mui/material/styles';
import {
  Assignment,
  Close,
  Download,
  Search,
  ExpandMore as ExpandMoreIcon,
} from '@mui/icons-material';

const MainContainer = styled(Box)(() => ({
  display: 'flex',
  flexDirection: 'column',
  minHeight: '100vh',
  backgroundColor: '#f5f7fa',
  padding: '16px'
}));

const HeaderCard = styled(Card)(({ theme }) => ({
  marginBottom: theme.spacing(2),
  borderRadius: '12px',
  border: '1px solid #e0e7ff'
}));

const HeaderContent = styled(Box)(({ theme }) => ({
  padding: theme.spacing(3),
  display: 'flex',
  alignItems: 'center',
  gap: theme.spacing(2)
}));

const FilterCard = styled(Card)(({ theme }) => ({
  marginBottom: theme.spacing(2),
  borderRadius: '12px',
  padding: theme.spacing(2)
}));

const StyledTable = styled(Table)(() => ({
  '& .MuiTableHead-root': {
    '& .MuiTableRow-root': {
      '& .MuiTableCell-root': {
        backgroundColor: '#f8fafc',
        fontWeight: 600,
        borderBottom: '2px solid #e2e8f0',
        whiteSpace: 'nowrap'
      }
    }
  },
  '& .MuiTableBody-root': {
    '& .MuiTableRow-root': {
      '&:nth-of-type(even)': {
        backgroundColor: '#f8fafc'
      },
      '&:hover': {
        backgroundColor: '#e2e8f0'
      },
      '& .MuiTableCell-root': {
        borderBottom: '1px solid #e2e8f0',
        fontSize: '0.875rem'
      }
    }
  },
  "& thead": {
    "& tr": {
      "& th": {
        textAlign: "center", // align="center"
        whiteSpace: "normal", // sx={{ whiteSpace: 'normal' }}
        lineHeight: 1.2, // sx={{ lineHeight: 1.2 }}
        borderRight: "1px solid #e0e0e0", // 垂直框線
        "&:last-child": {
          borderRight: "none", // 最後一欄不需要右邊框線
        },
        // 特定欄位寬度設定
        "&:nth-of-type(1)": { width: "50px" }, // NO
        "&:nth-of-type(2)": { width: "60px" }, // 類型
        "&:nth-of-type(3)": { width: "60px" }, // 信箱
        "&:nth-of-type(4)": { width: "60px" }, // 信件主旨
        "&:nth-of-type(5)": { width: "60px" }, // 預計寄送時間
        "&:nth-of-type(6)": { width: "60px" }, // 實際寄送時間
        "&:nth-of-type(7)": { width: "140px" }, // 郵件讀取資訊
        "&:nth-of-type(8)": { width: "140px" }, // 按鈕點擊資訊
        "&:nth-of-type(9)": { width: "140px" }, // 附件開啟資訊
        "&:nth-of-type(10)": { width: "140px" }, // url連線資訊
        "&:nth-of-type(11)": { width: "140px" }, // QR Code 資訊
        "&:nth-of-type(12)": { width: "140px" }, // 表格輸入資訊
        "&:nth-of-type(13)": { width: "80px" }, // 寄送結果
      }
    }
  },
  "& tbody": {
    "& tr": {
      "& td": {
        textAlign: "center",
        whiteSpace: "normal",
        lineHeight: 1.2,
        wordBreak: "keep-all", // 保持單詞完整，不斷字
        overflowWrap: "break-word", // 當單詞太長時才斷字
        borderRight: "1px solid #e0e0e0",
        "&:last-child": {
          borderRight: "none",
        }
      }
    }
  }
}));


// 格式化日期時間
const formatDateTime = (timestamp) => {
  if (!timestamp) return '-';
  const date = new Date(timestamp * 1000);
  return date.toLocaleString('zh-TW');
};

// 格式化輸入資訊 (嘗試解析 JSON)
const formatInputInfo = (info) => {
  if (!info) return '-';
  try {
    // 嘗試解析 JSON
    // 注意：有時候 info 可能已經是 Object (如果 axios 自動解析了)，
    // 但根據後端回傳通常是 array of strings (because second_input_info is TEXT[] in DB)
    // 且如果是 JSON string, 需要 JSON.parse

    let parsed = info;
    if (typeof info === 'string') {
      // 檢查是否像 JSON
      if (info.trim().startsWith('{') || info.trim().startsWith('[')) {
        parsed = JSON.parse(info);
      }
    }

    if (typeof parsed === 'object' && parsed !== null) {
      // 如果是物件，格式化為 "key: value"
      return Object.entries(parsed).map(([key, value]) => `${key}: ${value}`).join(', ');
    }

    return info; // 回傳原始字串
  } catch {
    return info; // 解析失敗，回傳原始字串
  }
};

// 顯示 Log 資訊的共用元件（count 為該觸發總次數，>1 時在右下角顯示小徽章）
const LogInfo = ({ time, src, dev, count }) => {
  if (!time) return '-';
  const showCount = Number(count) > 1;
  return (
    <Box sx={{ position: 'relative', pr: showCount ? 2.5 : 0, pb: showCount ? 1 : 0 }}>
      <Typography variant="body2" sx={{ fontWeight: 'bold' }}>
        {formatDateTime(time)}
      </Typography>
      <Typography variant="body2">
        {src}
      </Typography>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.2, mt: 0.5 }}>
        {dev}
      </Typography>
      {showCount && (
        <Typography
          component="span"
          title={`共觸發 ${count} 次`}
          sx={{
            position: 'absolute',
            right: 0,
            bottom: 0,
            fontSize: '0.7rem',
            fontWeight: 700,
            lineHeight: 1.4,
            color: '#d32f2f',
            backgroundColor: '#ffebee',
            border: '1px solid #ffcdd2',
            borderRadius: '10px',
            px: 0.7
          }}
        >
          ×{count}
        </Typography>
      )}
    </Box>
  );
};

// 取得當前登入者 + 任務 uuid 的 localStorage key
const getFilterIpStorageKey = (uuid = '') => {
  try {
    const token = window.localStorage.getItem('accessToken');
    if (!token) return `filterIp_guest_${uuid}`;
    const decoded = jwtDecode(token);
    return `filterIp_${decoded.username || 'guest'}_${uuid}`;
  } catch {
    return `filterIp_guest_${uuid}`;
  }
};

const defaultFiltersBase = {
  searchText: '', dateFrom: '', dateTo: '', resultType: 'all',
  showAccessed: false, showClicked: false, showFiled: false,
  sortBy: 'target_email', rowsPerPage: 20, sort: 'asc', filterIp: ''
};

export default function TaskDetail(props) {
  if (!props.open || !props.task) return null;
  try {
    const source = detailSource(props.task);
    return <TaskDetailContent key={source.key} {...props} source={source} />;
  } catch (failure) {
    return <Drawer anchor="right" open onClose={props.onClose}><Alert severity="error">{failure.message}</Alert><Button onClick={props.onClose}>關閉</Button></Drawer>;
  }
}

function TaskDetailContent({ task, open, onClose, source: sourceProp }) {
  // 父層每次重新渲染都會用 detailSource() 產生新的 source 物件；
  // key 已等於 source.key，所以同一個實例內的來源固定不變，在此鎖定第一次的值，
  // 避免 fetchTaskLogs 因物件參照變動而重建，導致明細 API 被反覆呼叫、畫面閃爍。
  const [source] = useState(sourceProp);
  const storageId = source.key;
  const alive = useRef(true);
  const logRequest = useRef(null);
  const [snapshot, setSnapshot] = useState(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; logRequest.current?.abort(); };
  }, []);
  const [taskData, setTaskData] = useState(null);
  const [mailTemplates, setMailTemplates] = useState([]);
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [page, setPage] = useState(0);
  const [selectedUuids, setSelectedUuids] = useState([]);  // 勾選受測者並下載
  const [totalLogs, setTotalLogs] = useState(0);
  const [nowRowsPerPage, setNowRowsPerPage] = useState(20);
  const [isAsc, setIsAsc] = useState(false); // false for 'desc', true for 'asc'
  const [downloading, setDownloading] = useState(false);
  const [downloadingLinks, setDownloadingLinks] = useState(false);
  const [selectAllAcrossPages, setSelectAllAcrossPages] = useState(false); // 是否選取所有頁面所有資料
  const [acctControl, setAcctControl] = useState([false, false, false, false, false]);


  // 篩選條件（filterIp 在 Dialog 開啟時再從 localStorage 讀取）
  const [filters, setFilters] = useState(defaultFiltersBase);
  const [pendingFilters, setPendingFilters] = useState(defaultFiltersBase);

  // 載入任務詳細資料
  const fetchTaskLogs = useCallback(async () => {
    if (!ready) return;
    logRequest.current?.abort();
    const controller = new AbortController();
    logRequest.current = controller;

    try {
      setLoading(true);
      setError(null);
      // 獲取詳細日誌 (帶上所有參數)
      const request = detailRequest(source, task, page, filters);
      const response = await axios.post(request.url, request.body, { signal: controller.signal });
      const result = detailRows(response.data, source.backup);
      if (!alive.current || controller.signal.aborted) return;
      setLogs(result.rows);
      setTotalLogs(result.total);
    } catch (err) {
      if (!alive.current || controller.signal.aborted) return;
      setError(err.response?.data?.detail || err.message || "獲取日誌資料失敗");
      setLogs([]);
      setTotalLogs(0);
    } finally {
      if (alive.current && !controller.signal.aborted) setLoading(false);
    }
  }, [ready, source, task, page, filters]);

  // 首次載入或任務變更時，載入固定資訊
  useEffect(() => {
    const controller = new AbortController();
    const fetchInitialData = async () => {
      setReady(false);
      setLoading(true);
      setError(null);
      setAcctControl(source.backup ? [true, true, true, true, true] : [
        !!task.send,
        !!task.failed,
        !!task.notyet,
        !!task.notTriggered,
        !!task.triggered
      ]);

      // 從 localStorage 讀取該任務專屬的排除 IP
      const taskSavedIp = window.localStorage.getItem(getFilterIpStorageKey(storageId)) || '';
      const taskFilters = { ...defaultFiltersBase, filterIp: taskSavedIp };
      setFilters(taskFilters);
      setPendingFilters(taskFilters);

      // 重置狀態
      setLogs([]);
      setTotalLogs(0);
      setPage(0);
      setTaskData(null);

      try {
        if (source.backup) {
          const response = await axios.get(source.base, { signal: controller.signal });
          const data = backupHeader(response.data, task.backup_id);
          if (controller.signal.aborted) return;
          setSnapshot(data);
          setTaskData(data.stats_snapshot || {});
          setMailTemplates(data.templates);
          setReady(true);
          return;
        }
        const [taskResponse, mtmplResponse] = await Promise.all([
          axios.post("/api/get_sendlog_stats", {
            sendtask_uuids: [task.sendtask_uuid]
          }, { signal: controller.signal }),
          axios.get("/api/get_mtmpl", { signal: controller.signal })
        ]);
        if (controller.signal.aborted) return;

        const taskResult = taskResponse.data;
        if (taskResult.status === "success" && taskResult.data.length > 0) {
          setTaskData(taskResult.data[0]);
        }

        const mtmplResult = mtmplResponse.data;
        if (mtmplResult.status === "success") {
          setMailTemplates(mtmplResult.data || []);
        }
        setReady(true);
      } catch (error) {
        if (!controller.signal.aborted) {
          setError(error.response?.data?.detail || error.message || '獲取初始資料失敗');
          setLoading(false);
        }
      }
    };
    if (open && task) {
      fetchInitialData();
    };
    return () => controller.abort();
  }, [open, task, source.backup, source.base, storageId]);

  // 當分頁、篩選條件改變時，重新獲取日誌資料
  useEffect(() => {
    if (open && task && ready) {
      setSelectedUuids([]);
      setSelectAllAcrossPages(false);
      fetchTaskLogs();
    }
    return () => logRequest.current?.abort();
  }, [open, task, ready, fetchTaskLogs]);

  // 當 Drawer 關閉時 (open 變為 false)，重置所有狀態
  useEffect(() => {
    if (!open) {
      // 清理舊資料
      setLogs([]);
      setTaskData(null);
      setPage(0);

      // 重置為空白狀態（下次開啟對應任務時再從 localStorage 讀取）
      setFilters(defaultFiltersBase);
      setPendingFilters(defaultFiltersBase);

      setSelectedUuids([]);
      setSelectAllAcrossPages(false);
      setNowRowsPerPage(20);
      setIsAsc(false);
    }
  }, [open]);

  const handleDownloadXlsx = async (includeEventUrls = false) => {
    if (!source.backup && !task?.sendtask_uuid) {
      console.error("沒有 task uuid，無法下載");
      alert("沒有任務 UUID，無法下載");
      return;
    }

    const setDownloadState = includeEventUrls ? setDownloadingLinks : setDownloading;
    setDownloadState(true);
    try {
      const body = {
        sendtask_uuid: task.sendtask_uuid,
        name: task.name
      };

      const response = source.backup ? await axios.get(`${source.base}/export.xlsx`, { responseType: 'blob' }) : await axios.post(
        includeEventUrls ? "/api/download_sendlog_links_xlsx" : "/api/download_sendlog_xlsx",
        body,
        {
          responseType: 'blob', // 告訴 axios 預期接收的是二進位檔案資料
        }
      );
      if (!alive.current) return;

      if (response.status !== 200) {
        throw new Error(`下載失敗: ${response.statusText}`);
      }

      const blob = response.data;
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.style.display = "none";
      a.href = url;
      a.download = source.backup ? `task-backup-${task.backup_id}.xlsx` : `${task.name}${includeEventUrls ? '_含觸發網址' : ''}.xlsx`;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);

    } catch (err) {
      if (!alive.current) return;
      console.error("下載 XLSX 失敗:", err);
      let errorMessage = err.message || "發生未知錯誤";
      if (err.response?.data instanceof Blob) {
        try {
          const errorText = await err.response.data.text();
          if (err.response.data.type.includes('application/json')) {
            const errorData = JSON.parse(errorText);
            errorMessage = typeof errorData.detail === 'string' ? errorData.detail : errorText;
          } else if (errorText) {
            errorMessage = errorText;
          }
        } catch {
          errorMessage = err.message || "無法讀取下載錯誤";
        }
      }
      alert(`下載失敗: ${errorMessage}`);
    } finally {
      if (alive.current) setDownloadState(false);
    }
  };

  const handleDeleteTriggerData = async (uuid, sendtask_uuid) => {
    if (source.backup) return;
    if (!uuid || !sendtask_uuid) return;
    if (!window.confirm("確定要刪除這位受測者的所有觸發紀錄嗎？此動作無法復原。")) return;

    try {
      setLoading(true);
      const response = await axios.post("/api/clear_trigger_data", {
        uuid: uuid,
        sendtask_uuid: sendtask_uuid
      });

      if (response.data.status === "success") {
        alert("已清除觸發紀錄");
        // 重新整理資料
        fetchTaskLogs();
      } else {
        alert(response.data.message || "清除失敗");
      }
    } catch (e) {
      console.error(e);
      alert("清除失敗: " + (e.response?.data?.message || e.message));
    } finally {
      setLoading(false);
    }
  };

  const handleChangePage = (event, newPage) => {
    setPage(newPage);
  };

  return (
    <>
      <Drawer
        anchor="right" // <--- 讓它從右邊出來
        open={open}
        onClose={onClose}
        sx={{
          // 關鍵：使用 '& .MuiDrawer-paper' 選擇器
          // 來鎖定 Drawer 內部的 Paper 元件
          '& .MuiDrawer-paper': {
            width: { xs: '100%', md: '90%' },
            maxWidth: '1900px', // 'xl' 的寬度
          }
        }}
      >
        <Box sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '12px 24px', // 同 DialogTitle 的 padding
          borderBottom: 1,
          borderColor: 'divider',
          // 讓標題列固定在最上方
          position: 'sticky',
          top: 0,
          backgroundColor: 'white',
          zIndex: 10 // 確保在內容之上
        }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
            <Typography variant="h6">{source.backup ? '備援明細（唯讀）' : '任務詳細資訊'}</Typography>
          </Box>
          <IconButton onClick={onClose} aria-label="關閉明細">
            <Close />
          </IconButton>
        </Box>

        {/* [新增] 一個可滾動的容器 (取代 DialogContent) */}
        <Box sx={{
          height: '100%',
          overflowY: 'auto'
        }}>
          <MainContainer>
            {/* 任務基本資訊 */}
            {task && taskData && (
              <HeaderCard>
                <HeaderContent sx={{ flexWrap: 'wrap', minWidth: 0 }}>
                  <Avatar sx={{ bgcolor: '#3b82f6', width: 56, height: 56 }}>
                    <Assignment />
                  </Avatar>
                  <Box sx={{ flex: 1, minWidth: 180, overflowWrap: 'anywhere' }}>
                    <Typography variant="h6" sx={{ fontWeight: 600, mb: 1 }}>
                      {source.backup ? snapshot?.task_snapshot?.sendtask_id || snapshot?.sendtask_id : task.name}
                    </Typography>
                    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                      {source.backup ? snapshot?.source_task_uuid : task.sendtask_uuid}
                    </Typography>
                    {source.backup && snapshot && <Box sx={{ mb: 1 }}>
                      <Typography variant="body2">備援識別：{snapshot.backup_id}</Typography>
                      <Typography variant="body2">原版本建立：{backupTime(snapshot.source_create_ut, true)}</Typography>
                      <Typography variant="body2">備援時間：{backupTime(snapshot.backed_up_at)}</Typography>
                      <Typography variant="body2">統計快照基準：{snapshot.stats_snapshot_at ? backupTime(snapshot.stats_snapshot_at) : '未記錄；數值為備援時保存的統計'}（非現在今日統計）</Typography>
                      {!snapshot.stats_snapshot && <Alert severity="warning">此備援未保存統計</Alert>}
                      <Chip label="唯讀快照" size="small" />
                    </Box>}
                    {(!source.backup || snapshot?.stats_snapshot) && <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap' }}>
                      <Chip
                        label={`觸發率: ${taskData.totalsuccess > 0 ? ((taskData.totaltriggered / taskData.totalplanned) * 100).toFixed(1) : 0}%`}
                        color="warning"
                        size="small"
                      />
                      <Chip
                        label={`總信件數: ${taskData.totalplanned || 0}`}
                        color="info"
                        size="small"
                      />
                      <Chip
                        label={`已寄出: ${taskData.totalsuccess + taskData.totalfailed || 0}`}
                        color="success"
                        size="small"
                      />
                      <Chip
                        label={`已觸發: ${taskData.totaltriggered || 0}`}
                        color="error"
                        size="small"
                      />
                    </Box>}
                  </Box>
                  <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                    <Button
                      variant="contained"
                      size="small"
                      startIcon={downloading ? <CircularProgress size={20} color="inherit" /> : <Download />}
                      onClick={() => handleDownloadXlsx()}
                      disabled={downloading || loading || !!error || !ready}
                    >
                      {downloading ? '下載中...' : source.backup ? '匯出完整備援' :
                        (selectedUuids.length > 0 || selectAllAcrossPages) ? '下載選取資料' : '下載全部資料'
                      }
                    </Button>
                    {!source.backup && <Button
                      variant="outlined"
                      size="small"
                      startIcon={downloadingLinks ? <CircularProgress size={20} color="inherit" /> : <Download />}
                      onClick={() => handleDownloadXlsx(true)}
                      disabled={downloadingLinks}
                    >
                      {downloadingLinks ? '下載中...' : '下載全部資料(含觸發網址)'}
                    </Button>}
                  </Box>
                </HeaderContent>
              </HeaderCard>
            )}

            <FilterCard>
              <Accordion sx={{ boxShadow: 'none', '&:before': { display: 'none' } }}>
                <AccordionSummary expandIcon={<ExpandMoreIcon />}>
                  <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
                    篩選項目
                  </Typography>
                </AccordionSummary>
                <AccordionDetails>
                  <Divider />
                  <br />
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap', mb: 2 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 2, flexWrap: 'wrap' }}>
                      <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
                        寄送時間
                      </Typography>
                      <TextField
                        size="small"
                        type="date"
                        label="起始日期"
                        value={pendingFilters.dateFrom}
                        onChange={(e) => setPendingFilters({ ...pendingFilters, dateFrom: e.target.value })}
                        InputLabelProps={{ shrink: true }}
                        sx={{ width: 150 }}
                      />
                      <TextField
                        size="small"
                        type="date"
                        label="結束日期"
                        value={pendingFilters.dateTo}
                        onChange={(e) => setPendingFilters({ ...pendingFilters, dateTo: e.target.value })}
                        InputLabelProps={{ shrink: true }}
                        sx={{ width: 150 }}
                      />
                      <FormControl size="small" sx={{ minWidth: 120 }}>
                        <Select
                          value={pendingFilters.resultType}
                          onChange={(e) => setPendingFilters({ ...pendingFilters, resultType: e.target.value })}
                        >
                          <MenuItem value="all">ALL</MenuItem>
                          {acctControl[0] && <MenuItem value="send">已寄出</MenuItem>}
                          {acctControl[1] && <MenuItem value="failed">寄出失敗</MenuItem>}
                          {acctControl[2] && <MenuItem value="notyet">待寄出</MenuItem>}
                          {acctControl[3] && <MenuItem value="notTriggered">未觸發</MenuItem>}
                          {acctControl[4] && <MenuItem value="triggered">已觸發</MenuItem>}
                        </Select>
                      </FormControl>
                      <TextField
                        size="small"
                        placeholder="搜尋姓名或郵件位址"
                        value={pendingFilters.searchText}
                        onChange={(e) => setPendingFilters({ ...pendingFilters, searchText: e.target.value })}
                        InputProps={{
                          startAdornment: <Search sx={{ mr: 1, color: '#94a3b8' }} />
                        }}
                      />
                      <TextField
                        size="small"
                        label="排除IP"
                        placeholder="請填入排除ip，以逗點分隔，支援萬用字元(*)，例如：1.1.1.1, 1.2.3.*"
                        value={pendingFilters.filterIp || ''}
                        onChange={(e) => {
                          // 只允許 IPv4（數字、點）、IPv6（數字、a-f/A-F、冒號）、星號與逗點和空白
                          const sanitized = e.target.value.replace(/[^0-9a-fA-F.:,* ]/g, '');
                          setPendingFilters({ ...pendingFilters, filterIp: sanitized });
                        }}
                        InputLabelProps={{ shrink: true }}
                        sx={{ width: { xs: '100%', md: 500 }, maxWidth: '100%' }}
                      />
                    </Box>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap' }}>
                      {acctControl[4] &&
                        <>
                          <Typography variant="subtitle2">行為過濾：</Typography>
                          <FormControlLabel
                            control={
                              <Checkbox
                                checked={pendingFilters.showAccessed}
                                onChange={(e) => setPendingFilters({ ...pendingFilters, showAccessed: e.target.checked })}
                                size="small"
                              />
                            }
                            label="讀取"
                          />
                          <FormControlLabel
                            control={
                              <Checkbox
                                checked={pendingFilters.showClicked}
                                onChange={(e) => setPendingFilters({ ...pendingFilters, showClicked: e.target.checked })}
                                size="small"
                              />
                            }
                            label="點擊"
                          />
                          <FormControlLabel
                            control={
                              <Checkbox
                                checked={pendingFilters.showFiled}
                                onChange={(e) => setPendingFilters({ ...pendingFilters, showFiled: e.target.checked })}
                                size="small"
                              />
                            }
                            label="開啟"
                          />
                        </>}
                      <Typography variant="subtitle2">排序方式: </Typography>
                      <FormControl size="small" sx={{ minWidth: 160 }}>
                        <Select
                          value={pendingFilters.sortBy}
                          onChange={(e) => setPendingFilters({ ...pendingFilters, sortBy: e.target.value })}
                        >
                          <MenuItem value="target_email">郵件地址</MenuItem>
                          <MenuItem value="plan_time">預計寄送時間</MenuItem>
                          <MenuItem value="send_time">實際寄送時間</MenuItem>
                          <MenuItem value="person_info">姓名</MenuItem>
                        </Select>
                      </FormControl>
                      <FormControlLabel
                        control={
                          <Switch
                            checked={isAsc}
                            onChange={(e) => {
                              setIsAsc(e.target.checked);
                              setPendingFilters({ ...pendingFilters, sort: isAsc ? "asc" : "desc" });
                            }}
                            color="primary"
                          />
                        }
                        label={isAsc ? "正序" : "反序"}
                      />
                      <Typography variant="subtitle2">每頁 </Typography>
                      <FormControl size="small" sx={{ minWidth: 80 }}>
                        <Select
                          value={pendingFilters.rowsPerPage}
                          onChange={(e) => {
                            setPendingFilters({ ...pendingFilters, rowsPerPage: e.target.value });
                          }}
                        >
                          <MenuItem value={20}>20</MenuItem>
                          <MenuItem value={50}>50</MenuItem>
                          <MenuItem value={100}>100</MenuItem>
                          <MenuItem value={200}>200</MenuItem>
                        </Select>
                      </FormControl>
                      <Typography variant="subtitle2">筆 </Typography>
                    </Box>
                  </Box>
                  <Box sx={{ display: 'flex', gap: 2 }}>
                    <Button
                      variant="contained"
                      size="small"
                      color="secondary"
                      onClick={() => {
                        // 清除該任務專屬的 localStorage 排除 IP
                        window.localStorage.removeItem(getFilterIpStorageKey(storageId));
                        setPendingFilters(defaultFiltersBase);
                      }}>
                      清空
                    </Button>
                    <Button
                      variant="contained"
                      size="small"
                      onClick={() => {
                        // 儲存 filterIp 到 localStorage（以帳號 + 任務 uuid 為 key）
                        const storageKey = getFilterIpStorageKey(storageId);
                        if (pendingFilters.filterIp) {
                          window.localStorage.setItem(storageKey, pendingFilters.filterIp);
                        } else {
                          window.localStorage.removeItem(storageKey);
                        }
                        setFilters(pendingFilters);
                        setNowRowsPerPage(pendingFilters.rowsPerPage);
                        setPage(0);
                        setSelectedUuids([]);
                        setSelectAllAcrossPages(false);
                        // fetchTaskLogs();
                      }}>
                      查詢
                    </Button>
                  </Box>
                </AccordionDetails>
              </Accordion>
            </FilterCard>

            {/* 資料表格 */}
            {error && (
              <Alert severity="error" sx={{ mb: 2 }}>
                {error}
              </Alert>
            )}

            {loading ? (
              <Box display="flex" alignItems="center" justifyContent="center" minHeight="300px">
                <CircularProgress />
                <Typography sx={{ ml: 2 }}>載入中...</Typography>
              </Box>
            ) : (
              <Card sx={{ borderRadius: '12px', overflow: 'hidden' }}>
                <TablePagination
                  component="div"
                  count={totalLogs}
                  page={page}
                  onPageChange={handleChangePage}
                  rowsPerPage={nowRowsPerPage}
                  onRowsPerPageChange={() => { }}
                  rowsPerPageOptions={[]}
                  labelRowsPerPage=""
                  labelDisplayedRows={({ from, to, count }) =>
                    `${from}-${to} / 共 ${count} 筆`
                  }
                />
                {totalLogs > 0 && selectedUuids.length === logs.length && !selectAllAcrossPages &&
                  <Typography sx={{ ml: 2, mb: 1 }}>
                    已選取這個頁面上全部{logs.length}個項目
                    <Button
                      onClick={() => { setSelectAllAcrossPages(true); }}
                      variant="text"
                      size="small"
                      sx={{
                        textTransform: 'none',
                        minWidth: 'unset',
                        padding: '0 4px',
                        verticalAlign: 'baseline'
                      }}
                    >
                      選取所有篩選資料項目
                    </Button>
                  </Typography>
                }
                {selectAllAcrossPages &&
                  <Typography sx={{ ml: 2, mb: 1 }}>
                    已選取全部{totalLogs}個篩選資料項目
                    <Button
                      onClick={() => {
                        setSelectAllAcrossPages(false);
                        setSelectedUuids([]);
                      }}
                      variant="text"
                      size="small"
                      sx={{
                        textTransform: 'none',
                        minWidth: 'unset',
                        padding: '0 4px',
                        verticalAlign: 'baseline'
                      }}
                    >
                      清除選取資料項目
                    </Button>
                  </Typography>
                }
                <TableContainer sx={{ maxHeight: '60vh' }}>
                  <StyledTable stickyHeader>
                    <TableHead>
                      <TableRow>
                        <TableCell>
                          {/* 選取下載 <br /> */}
                          NO. <br />
                          {/* <Checkbox
                                checked={totalLogs > 0 && selectedUuids.length === logs.length}
                                indeterminate={selectedUuids.length > 0 && selectedUuids.length < logs.length}
                                onChange={e => {
                                  if (e.target.checked) {
                                      setSelectedUuids([
                                      ...new Set([...selectedUuids, ...logs.map(log => log.uuid)])
                                      ]);
                                  } else {
                                      setSelectedUuids([]);
                                      setSelectAllAcrossPages(false);
                                  }                                    
                                }}
                            /> */}
                        </TableCell>
                        <TableCell>類型</TableCell>
                        <TableCell>受測人</TableCell>
                        <TableCell>信件主旨</TableCell>
                        <TableCell>預計寄送時間</TableCell>
                        <TableCell>實際寄送時間</TableCell>
                        <TableCell>郵件讀取資訊</TableCell>
                        <TableCell>按鈕點擊資訊</TableCell>
                        <TableCell>附件開啟資訊</TableCell>
                        <TableCell>url連線資訊</TableCell>
                        <TableCell>QR Code 掃描資訊</TableCell>
                        <TableCell>表格輸入資訊</TableCell>
                        <TableCell>寄送結果</TableCell>
                        {/* <TableCell>操作</TableCell> */}
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {logs.map((log, index) => {
                        const globalIndex = page * nowRowsPerPage + index + 1;
                        const template = mailTemplates.find(
                          (tmpl) => tmpl.mtmpl_uuid === log.template_uuid
                        );
                        const templateTitle = template?.mtmpl_title;

                        return (
                          <TableRow key={log.id || index}>
                            <TableCell>
                              <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 0.5 }}>
                                {globalIndex}
                                {!source.backup && <Button
                                  variant="outlined"
                                  color="error"
                                  size="small"
                                  onClick={() => handleDeleteTriggerData(log.uuid, log.sendtask_uuid)}
                                  sx={{
                                    fontSize: '0.7rem',
                                    padding: '1px 4px',
                                    minWidth: 'auto',
                                    height: '22px'
                                  }}
                                >
                                  重置
                                </Button>}
                              </Box>
                            </TableCell>
                            <TableCell>
                              <Box>
                                <Chip
                                  label={log.access_dev ? '已觸發' :
                                    (log.send_time && log.send_res && log.send_res.includes("True")) ? '已寄出' :
                                      (log.send_time && log.send_res && log.send_res.includes("False")) ? '寄出失敗' : '待寄出'}
                                  size="small"
                                  color={log.access_dev ? 'error' :
                                    (log.send_time && log.send_res && log.send_res.includes("True")) ? 'success' :
                                      (log.send_time && log.send_res && log.send_res.includes("False")) ? 'secondary' : 'info'}
                                />
                              </Box>
                            </TableCell>
                            <TableCell>
                              <Typography>
                                {log.person_info || ''}
                              </Typography>
                              <Typography>
                                {log.target_email || ''}
                              </Typography>
                            </TableCell>
                            <TableCell>{templateTitle || log.template_uuid}</TableCell>
                            <TableCell>{formatDateTime(log.plan_time)}</TableCell>
                            <TableCell>{formatDateTime(log.send_time)}</TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.access_time}
                                src={log.access_src}
                                dev={log.access_dev}
                                count={log.access_count}
                              />
                            </TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.click_time}
                                src={log.click_src}
                                dev={log.click_dev}
                                count={log.click_count}
                              />
                            </TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.file_time}
                                src={log.file_src}
                                dev={log.file_dev}
                                count={log.file_count}
                              />
                            </TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.second_access_time}
                                src={log.second_access_src}
                                dev={log.second_access_dev}
                                count={log.second_access_count}
                              />
                            </TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.second_qrcode_time}
                                src={log.second_qrcode_src}
                                dev={log.second_qrcode_dev}
                                count={log.second_qrcode_count}
                              />
                            </TableCell>
                            <TableCell>
                              <LogInfo
                                time={log.second_input_time}
                                src={log.second_input_src}
                                dev={log.second_input_dev}
                                count={log.second_input_count}
                              />

                              {(log.second_input_info && (Array.isArray(log.second_input_info) ? log.second_input_info.length > 0 : true)) && (
                                <Box sx={{
                                  mt: 1,
                                  p: 1,
                                  backgroundColor: '#e3f2fd',
                                  borderRadius: '4px',
                                  border: '1px solid #90caf9'
                                }}>
                                  <Typography variant="body2" sx={{ wordBreak: 'break-word', color: '#1565c0', fontWeight: 500 }}>
                                    {Array.isArray(log.second_input_info)
                                      ? log.second_input_info.map(info => formatInputInfo(info)).join('; ')
                                      : formatInputInfo(log.second_input_info)
                                    }
                                  </Typography>
                                </Box>
                              )}
                            </TableCell>
                            <TableCell>
                              {log.send_res}
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </StyledTable>
                </TableContainer>
              </Card>
            )}
          </MainContainer>
        </Box>
      </Drawer>
    </>
  );
}