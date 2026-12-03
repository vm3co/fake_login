# 社交工程演練與管理系統 (Social Engineering & Dashboard)

這是一個用於社交工程演練的模擬系統，包含受測者觸發端 (Trigger App) 與管理者儀表板 (Admin App)。系統採用微服務架構，透過 Docker Compose 進行部署，並使用 Nginx 作為反向代理。

## 核心功能

- **Trigger App (受測者端)**：
  - 模擬登入頁面，記錄受測者的 IP 與輸入資料 (如 Email)。
  - 支援 QRCode 生成與追蹤。
  - 記錄使用者行為流程：開啟信件 -> 掃描 QRCode -> 點擊連結 -> 提交資料。

- **Admin App (管理端)**：
  - 提供視覺化儀表板 (Dashboard)。
  - 顯示任務列表與詳細統計數據 (寄送數、開啟數、點擊數、提交數等)。
  - 支援資料匯出 (CSV)。

## 技術架構

本專案使用以下技術堆疊：

- **Frontend (Admin)**: React (Vite), Material UI (MUI), ECharts
- **Backend (Admin & Trigger)**: Python FastAPI
- **Database**: PostgreSQL 16
- **Infrastructure**: Docker, Docker Compose, Nginx

## 專案結構

```
.
├── adminapp/       # 管理者後台 (包含 Frontend 與 Backend)
│   ├── frontend/   # React 前端原始碼
│   └── ...         # Python Backend 原始碼
├── triggerapp/     # 受測者觸發端 (Python FastAPI)
├── nginx/          # Nginx 設定檔
├── data/           # 資料庫資料 (Docker Volume)
├── pg_backup/      # 資料庫備份
├── docker-compose.yaml # Docker 編排檔
└── start.bat / start.sh # 啟動腳本
```

## 快速開始

### Word 報告轉 PPTX

目前 Compose 已預設啟用報告轉簡報，第一次啟動會自動建立報告專用資料表，使用既有 PostgreSQL 連線設定及私有命名卷。先建置前端，再於專案根目錄建置／啟動服務：

```sh
cd adminapp/frontend
npm run build
cd ../..
docker compose up -d --build
```

啟動完成後，以一般管理端或客戶帳號登入，開啟「報告轉簡報」，上傳既定格式 DOCX（上限 20 MiB），即可產生並下載可編輯的 PPTX；缺漏項目需本人確認後留空，不使用 AI 補值。platform_admin 不提供此功能。請使用 Nginx 管理後台網址（預設 http://localhost/），不要開啟受測者域名。

頁面頂端的「目前工作」切換既有工作；點「新增轉換」顯示上傳區。可拖曳一份DOCX或點選檔案，檢查後仍須按「上傳並轉換」，不會拖入即提交；資料夾／多檔／錯誤格式／空檔／超限均拒絕。工作名稱預設為原文件名，點工作標題旁鉛筆可編輯、儲存或取消。

「原始文件」與「簡報成果」分開呈現；工作名稱、原DOCX檔名、簡報下載檔名互不連動。簡報檔名預設沿用原文件名，可在成果區修改主檔名（1至180字，禁止路徑／控制字元／不安全符號），副檔名固定.pptx；只影響下載名稱，不重新生成、不延長期限。「下載原始DOCX」保留上傳位元組。兩種檔案限上傳者本人下載，完成後保留24小時並一起清理，原檔大小也計入配額。

正常取消顯示「取消中」或「已取消」，不當成轉換失敗；若取消時剛好已完成，以實際完成狀態為準。取消請求未獲確認會警告並重新查詢，不自動重送取消，也不先宣稱已取消。

舊版沒有記錄的文件名無法可靠還原，會顯示「舊工作（未記錄文件名）」並可手動命名；已被舊版刪除的原 DOCX 無法補回，需重新上傳才能使用原檔下載。

Compose 預設 `REPORT_PRESENTATION_ENABLED=true`、`REPORT_PRESENTATION_AUTO_SETUP=true`、同時處理 1 件。未指定 `REPORT_STORAGE_DATABASE_URL` 時，自動初始化模式會沿用 `POSTGRES_*`（未設定則與現有應用相同的預設）；需要獨立 DB 時可明確指定 URL。`.env` 或 shell 的明確設定仍優先，設為 false 不會被預設值覆蓋。

自動初始化支援全新報告結構，以及已知operations_v1／documents_v1到output_names_v1的檔名欄位升級，不修改業務資料表；不把drain／readonly改回active、不延長下載期限。升級前請等報告轉換完成並停止舊報告worker；仍有processing／publishing會拒絕升級，不強制中斷或刪資料。更舊／不完整／未知結構或錯誤卷權限仍會拒絕啟用；需按 [報告功能操作手冊](大型修改計畫/Word報告轉公版簡報/23_DPT-011_啟停部署與回復手冊.md) 處理。上述指令會載入既有開發override，並使用目前工作區程式；不代表不可變正式映像發布或原有任務／備援版本已通過上線門檻。本階段尚未提供預覽／PDF；後續規劃限定文件不送第三方、轉檔禁止連網且預覽資源自架。

### 任務版本同步與備援區（尚未正式上線）

- Dashboard 提供今日任務、全部任務；左側選單「任務歷史版本」提供獨立歷史快照列表與唯讀明細，客戶現行任務管理不混入歷史版本。歷史頁支援重建觀測檢查、整份Excel匯出及單份永久刪除，不代表全系統災難備份。
- 相同來源 UUID 的建立時間變更，會先保存固定舊版快照，再匯入乾淨新版；同版本更新保留本地事件。每份歷史使用獨立 backup_id，不能用來源 UUID 代替。
- 自動同步（每日清單／統計、今日建立／未完成排程、startup 初始化及 warming）只在任務結束當天與隔天下載同版本明細及更新統計，按 Asia/Taipei 日曆日判斷。例如 11/19 15:00 結束，11/20 01:00 仍更新，11/21 起略過。有效提前停止時間優先，否則依預演／正式模式採用結束時間；缺少有效時間維持同步，格式錯誤回報失敗。
- 超期後仍輕量檢查存在、建立版本與延期；刪除仍備援、重建仍完整匯入、延期重新進入時間窗可恢復同步。人工更新／重匯不受期限限制，十四天封存及陌生過期任務略過匯入政策不變。這不是成功補同步保證：隔天停機或同步失敗，過期後需人工補更新。略過不刷新統計（包括歷史 today 欄位），結果以 window_skipped_count／window_skipped_tasks 及 skip_reason=automatic_sync_window_closed 記錄；純略過不遞增 revision，僅封存狀態改變會通知刷新。
- 備援列表、唯讀明細、統計、樣板 metadata 與完整 Excel 都依該份快照讀取，不回退讀取同 UUID 現行資料。授權依備援當時的組織，不因現行任務換組織而改變。
- 今日／全部任務已移除「備援後重新匯入」操作入口；後端修復能力保留，不依 email 去重、不自動修復全庫。人工同版本重匯若沿用明細 UUID，晚到事件仍可能對應現行資料，不提供郵件世代辨識保證。
- 備援是同一 PostgreSQL 內的歷史資料，不是獨立災難備份；沒有因此新增定期備份或自動刪除政策。
- 正式切換前必須完成一次受控完整備份及獨立還原驗證，安排停寫／事件 queue 邊界及回復點。不可直接用下方啟動／重啟腳本當作版本升級程序，尤其不得選刪除 volume 的選項。

操作要求見 [TSB-017](大型修改計畫/任務同步版本化與獨立備援區/17_TSB-017_上線與回復作業.md)。僅合成資料的準備演練可從專案目錄執行：

```sh
bash adminapp/backend/scripts/tsb017_drill.sh
```

需要 Docker 與本機已有的 `fake_login-admin-app:latest`、`postgres:16-bookworm` 映像。工具使用已提交 HEAD 的程式，拒絕占用既有同名容器／網路，建立專用 tmpfs 資料庫，不讀 `.env`、不啟動 admin-app，也不操作 Compose。輸出位於限制權限的暫存目錄，僅含合成資料。這不替代正式資料庫的備份／還原驗證。

### 前置需求

- [Docker](https://www.docker.com/)
- [Docker Compose](https://docs.docker.com/compose/)

### 啟動服務

請依據您的作業系統執行對應的啟動腳本：

**Windows:**
```cmd
start.bat
```

**Linux / Mac:**
```bash
./start.sh
```

### 存取服務

啟動後，您可以透過瀏覽器存取以下服務 (預設使用 Port 80)：

- **管理後台 (Admin Dashboard)**: [http://localhost/](http://localhost/)
- **受測者觸發頁面 (Trigger App)**: [http://localhost/trigger/](http://localhost/trigger/)
  - *注意：Trigger App 通常需要配合特定的 UUID 參數使用，例如信件中的連結。*

## 開發說明

### 環境變數 (.env)
專案根目錄下的 `.env` 檔案包含資料庫連線資訊與其他設定，請確保該檔案存在並設定正確。

### 重新啟動
若修改了程式碼或設定，可使用以下腳本重新啟動服務：

**Windows:**
```cmd
restart.bat
```

**Linux / Mac:**
```bash
./restart.sh
```

## 路由規則 (Nginx)

Nginx 負責將請求分派至不同的服務：

- `/` -> **Admin Frontend** (靜態檔案)
- `/api/` -> **Admin Backend** (API 請求)
- `/trigger/` -> **Trigger App**
