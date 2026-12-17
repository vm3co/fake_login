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

封面及方法欄位一次定位原始範本標記再填入；來源原文即使含有[project_name]等字樣，也保留為一般文字，不會再當成範本標記替換。

頁面頂端的「目前工作」切換既有工作；點「新增轉換」顯示上傳區。可拖曳一份DOCX或點選檔案，檢查後仍須按「上傳並轉換」，不會拖入即提交；資料夾／多檔／錯誤格式／空檔／超限均拒絕。工作名稱預設為原文件主檔名，不含.docx，點工作標題旁鉛筆可編輯、儲存或取消。既有工作仍用完整原文件名作預設名稱時，也以主檔名顯示；不批次改寫資料庫或移除自訂名稱的副檔名。

「原始文件」與「簡報成果」分開呈現；工作名稱、原DOCX檔名、簡報下載檔名互不連動。簡報檔名預設沿用原文件名，可在成果區修改主檔名（1至180字，禁止路徑／控制字元／不安全符號），副檔名固定.pptx；只影響下載名稱，不重新生成、不延長期限。「下載原始DOCX」保留上傳位元組。兩種檔案限上傳者本人下載，完成後保留24小時並一起清理，原檔大小也計入配額。

正常取消顯示「取消中」或「已取消」，不當成轉換失敗；若取消時剛好已完成，以實際完成狀態為準。取消請求未獲確認會警告並重新查詢，不自動重送取消，也不先宣稱已取消。

舊版沒有記錄的文件名無法可靠還原，會顯示「舊工作（未記錄文件名）」並可手動命名；已被舊版刪除的原 DOCX 無法補回，需重新上傳才能使用原檔下載。

Compose 預設 `REPORT_PRESENTATION_ENABLED=true`、`REPORT_PRESENTATION_AUTO_SETUP=true`、同時處理 1 件。未指定 `REPORT_STORAGE_DATABASE_URL` 時，自動初始化模式會沿用 `POSTGRES_*`（未設定則與現有應用相同的預設）；需要獨立 DB 時可明確指定 URL。`.env` 或 shell 的明確設定仍優先，設為 false 不會被預設值覆蓋。

自動初始化支援全新報告結構，以及已知operations_v1／documents_v1／output_names_v1到pdf_v1的加欄升級，不修改業務資料表；不把drain／readonly改回active、不延長下載期限。升級前請等報告轉換完成並停止舊報告worker；仍有processing／publishing會拒絕升級，不強制中斷或刪資料。更舊／不完整／未知結構或錯誤卷權限仍會拒絕啟用；需按 [報告功能操作手冊](大型修改計畫/Word報告轉公版簡報/23_DPT-011_啟停部署與回復手冊.md) 處理。上述指令會載入既有開發override，並使用目前工作區程式；不代表不可變正式映像發布或原有任務／備援版本已通過上線門檻。

### 文件預覽與自動 PDF

簡報完成後，系統會自動排入雙PDF，同一工作優先轉「簡報PDF」，再轉「原DOCX PDF」，不必先點預覽，關閉頁面也會繼續；已在處理中的轉檔不強制中斷。PPTX完成即可下載，PDF有獨立排隊／處理／完成／失敗狀態；PDF失敗不把簡報改為失敗，可由本人明確重試，不無限自動重送。有效期內的既有工作若尚未有PDF狀態，也會在active模式自動補排；舊原DOCX已刪除仍無法補回。

「文件預覽」提供原DOCX／簡報PPTX分頁、翻頁、縮放、符合寬度、全螢幕及兩種PDF下載。PDF是LibreOffice轉出的唯讀靜態畫面，不是線上Office編輯器；分頁、字型替代、陰影及換行不保證與Word／PowerPoint完全一致。原文件PDF以原DOCX主檔名加_doc.pdf，簡報PDF以簡報主檔名加_ppt.pdf；例如123.docx預設下載123_doc.pdf與123_ppt.pdf，自訂簡報檔名後只影響後者。原DOCX／PPTX下載名稱不加這兩種後綴。

桌面採左側工作資訊／下載、右側固定可見的預覽，預設顯示簡報PPTX；預覽畫面獨立捲動，手機改為上下排列。同一工作內兩份文件第一次開啟才載入，切換分頁保留各自頁碼、縮放與捲動位置，刷新工作狀態或改名不重新取PDF。離開工作、離頁或到期會釋放文件與worker，不存入瀏覽器持久快取；重新開啟工作仍須本人授權取檔。

Nginx須把.mjs以application/javascript提供，否則PDF.js的module worker會被瀏覽器拒絕，出現PDF可下載但不能預覽的情況。本版已補上MIME對應；部署時須重新建置並更新Nginx容器，不能只重新整理瀏覽器或只更新API。預覽取得失敗可按「重新載入預覽」重新讀取既有PDF，不會重新轉檔或延長期限。

預覽畫布的實際像素上限為8MP、單邊12,000像素；高DPI裝置必要時降低渲染倍率，避免裝置像素比放大後突破限制。異常或超大頁面仍拒絕配置畫布，不影響原文件／簡報下載。

Compose會一併建置／啟動`report-renderer`：`network_mode: none`、UID1000、唯讀根目錄、無應用秘密或Docker socket，只掛獨立交換卷，不掛完整原檔卷。文件不送第三方，外部圖片不連網補抓；PDF.js、worker、字型及CMap全由本站供應。容器與應用的其他既有外部API不屬於這個無網路沙箱，不應把它誤認為整個系統都不能連外。

預設`REPORT_PDF_ENABLED=true`，全域一次轉一份PDF，每份最多50MiB／500頁；renderer容器1GiB記憶體、CPU120秒／wall180秒，API等候轉檔結果240秒。派送遇到PPTX worker暫時持鎖會保留排隊；結果已完成但本人下載持鎖時，保留同一份PDF等待發布，不再套用無結果逾時，仍受原工作24小時期限約束。沿用全域2GiB／每人200MiB配額並預留交換與發布空間，另要求交換卷檔案系統至少600MiB可用；磁碟餘裕不足會拒絕PDF而保留原下載。兩份PDF與原工作同時到期，預覽／重試／改名不延長24小時期限。`REPORT_PDF_ENABLED=false`可停用新PDF處理，已生成且未到期PDF仍可經本人API下載。

建置時可能需要網路下載軟體套件，但不攜帶客戶文件；執行期renderer沒有網路。詳細操作、安全驗收及限制見 [DPT-013](大型修改計畫/Word報告轉公版簡報/26_DPT-013_內網自動PDF與文件預覽.md)。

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
