# DPT-013 內網自動 PDF 與文件預覽

| 項目 | 內容 |
| --- | --- |
| 核准 | 使用者2026-12-03明確要求「都提供、不須節省資源，直接轉換」，已核准實作 |
| 狀態 | 原功能及命名／預覽補修已提交d93cebc；第8節鎖定補修已驗證、尚未提交，未push／代為部署 |
| 基準 | DPT-012已提交6f8fe7b；不修改DOCX原文契約、PPTX範本、任務同步或其他未提交功能 |
| 交付 | 原DOCX／生成PPTX自動轉PDF、本人預覽與雙PDF下載、無網路renderer及故障清理 |

## 1. 使用者契約

不是按需才生成。啟用PDF的runtime在PPTX發布時排入source與presentation兩份PDF；後端持續處理，不依賴瀏覽器開啟。active模式也會為未到期、沒有PDF狀態的既有工作補排。缺漏文件仍先完成既有本人確認／PPTX生成流程，不在上傳前或等待確認時轉PDF。

PPTX完成即可下載，PDF另有queued／rendering／ready／failed狀態。失敗不改PPTX完成狀態；本人可在active及原期限內明確retry，其他模式不接新重試。同一份ready輸出重複預覽／下載不重轉；改簡報檔名只改下載名稱，不改內容／雜湊／期限。原文件PDF沿原DOCX主檔名加_doc.pdf，簡報PDF沿自訂PPTX主檔名加_ppt.pdf。

預覽提供原始DOCX／簡報PPTX分頁、頁碼、上一頁／下一頁、縮放、符合寬度、全螢幕及兩種PDF下載。只是靜態PDF畫面，不提供Office編輯、動畫、投影片播放、外部連結或表單互動。PDF.js以canvas畫頁，停用eval／XFA／annotation渲染，對異常尺寸及超大像素頁拒絕配置。切工作／分頁／離頁會中止取得檔案並銷毀PDF worker。

## 2. 無外送與隔離架構

API授權／DB／quota → 私有交換命名卷 → 無網路LibreOffice renderer → API驗證並發布PDF → 本人授權API → 本站PDF.js。

- renderer使用network_mode:none，啟動時檢查只有lo介面，若接上網路則拒絕。無ports、env_file、DB帳密、應用憑證／API key、Docker socket；不掛完整report_presentations_data，只掛report_pdf_exchange。
- UID1000／GID1000、唯讀rootfs、cap_drop ALL、no-new-privileges、128 pids、1GiB RAM、1 CPU、512MiB /tmp tmpfs。交換根目錄由映像建立為UID1000／0700；錯owner／寬鬆權限拒絕，不自動chown。
- 每份請求用隨機UUID目錄、固定檔名、0600、NOFOLLOW、單連結檢查，來源size／SHA256相符才處理。不用使用者文件名作路徑，結果也由API重新核對。
- renderer以共享卷的全域鎖單工，單份請求獨占鎖避免API清理搶刪；每次轉檔獨立profile／暫存目錄，巨集安全等級3、不更新外部文件內容。即使Office內容含外部圖片，容器也無路由補抓。
- PDF.js5.4.624、worker、standard fonts／CMap及共用Roboto／Material Icons／highlight樣式全隨前端打包。移除共用HTML原有Google Fonts／cdnjs連結，避免預覽入口仍連外取資源；不是在前端嵌入Google或Microsoft線上預覽。

隔離保證針對renderer及預覽資源，不表示可連業務DB／SE2的既有API也被禁止連網。經核准的瀏覽器與本站仍會傳輸文件給本人；若部署路徑經外部反向代理，代理是否可見內容屬於環境另行控管，不由無網路renderer替代。建置下載套件與執行期文件外送分開，建置不需要客戶文件。

## 3. 狀態、配額與生命週期

API coordinator沿用報告transaction advisory lock控制全域派送與metadata，每輪最多派一份；受限PDF解析在交易外，避免占住報告鎖。來源複製、結果檢查與原子rename使用私有檔案抽象，發布碰到下載SH鎖則稍後重試，不把它當轉檔失敗。

每份PDF最大50MiB／500頁，來源最大200MiB。轉檔child CPU120秒、wall180秒、core0、輸出檔大小限制；API等待結果240秒，無結果時失敗並釋放交換／發布預留。PDF解析另用child，CPU10秒／AS512MiB／wall15秒，限制輸出，只傳必要環境，不帶應用秘密。拒絕加密、損壞、JavaScript／AA／表單；LibreOffice正常的內部頁面OpenAction目的地可接受，不接受主動動作字典。

原配額全域2GiB／owner200MiB未放寬；派送另預留來源交換副本＋兩份50MiB上限空間，成品實際大小計入reserved_bytes。交換檔案系統需600MiB可用餘裕，容器tmpfs另受512MiB及記憶體硬限制。無空間時PDF失敗、原DOCX／PPTX仍保留。使用者要求直接轉換不代表無限併發或移除資源防護。

兩份PDF沿用PPTX的expires_at，24小時不重新起算。既有下載60秒idle／1800秒absolute lease及flock共用；到期立即拒絕新下載。來源／PPTX／兩PDF及.part一併由原300秒清理；PDF狀態同步expired。交換請求完成／失敗即清除，失聯孤兒超過300秒後對帳，仍被renderer鎖住則寫cancel，待退出再清理。renderer中斷留下的result.part在重取獨占鎖後刪除再轉；正常SIGTERM也能取消目前child。

PDF失敗不自動無限retry；API／renderer重啟保留同一請求token，仍在期限內可接續，不重複派送。API停用／停止時不再派新工作，renderer可完成既有交換結果，後續啟動再接回；完全停用期間不能依賴API自動清理，部署者須依保留政策明確對帳。

drain停止新報告／確認／PDF重試，完成已排PDF；readonly需先drain，且所有有效queued／rendering PDF也排空。readonly只提供既有成品／預覽，不補排新PDF。REPORT_PDF_ENABLED=false不啟動coordinator、不排新PDF；已存在PDF仍可下載。若曾有pending PDF後停用，應先恢復處理並排空或按保留期限清理，不直接SQL清狀態。

## 4. 結構、部署與回復

六張報告專用表數量不變，report_files新增pdf_exports JSONB NOT NULL DEFAULT '{}'。第六標記20261203_report_pdf_v1；runtime_settings仍為documents_v1，本標記是啟動閘門，不宣稱能fence所有舊worker。

AUTO_SETUP=true可在已知operations／documents／output_names結構上先完成既有加欄，再執行migrate_report_pdf；未知版本、部分結構或processing／publishing拒絕，保留mode／concurrency／job_id／名稱／期限，不寫業務表。升級前等報告完成、停止全部舊報告worker，不能滾動混跑。舊已刪DOCX無法恢復，只能提供仍存在的PPTX PDF。

使用者維持原流程：前端npm run build，再專案根目錄docker compose up -d --build。Compose預設REPORT_PDF_ENABLED=true，新增report-renderer與report_pdf_exchange卷；不需主機裝Office／LibreOffice。套件／映像初次建置可能需網路下載，但renderer執行時無網路。Nginx設定須一併更新，將.mjs對應application/javascript；只更新API或重新整理瀏覽器不足以套用此修正。

AUTO_SETUP=false時以新版映像手動migrate／migrate-runtime／migrate-operations／migrate-documents後，再執行：

```sh
python -m backend.scripts.report_storage_admin migrate-pdf --confirm-database <db-name> --apply
```

設定REPORT_PDF_EXCHANGE_ROOT預設/var/lib/report-pdf-exchange，API與renderer須同一專用卷／UID。不要把.env套給renderer，不掛Docker socket、不改network_mode。受控正式發布另建置三個成品：admin API、Nginx及renderer；保存版本/digest／字型／來源manifest，浮動apt/base不保證另一時間byte-identical。

回復優先相容PDF結構的映像；若回舊版應報告enabled=false保護新檔案白名單與狀態，不能DROP欄位／改回version／刪卷強行啟動。暫存文件／PDF不提交Git、不自動納入業務備份。沒有提供任意Office檔案上傳或舊PPT轉換的新入口。

## 5. 驗收結果

| 檢查 | 實際證據 |
| --- | --- |
| 最後乾淨API映像全部報告測試 | 221項、0 skipped通過，174.828秒 |
| 前端工具／lint／build | 32項通過；觸及頁面／hook／入口／腳本lint及production build通過；既有chunk提醒保留 |
| 無網路真實轉檔 | DOCX 3頁、PPTX 29頁；初期合成fixture DOCX為2頁，與另一份3頁樣本不同，不宣稱頁數應完全一致 |
| 網路防護 | network:none只有lo、對外connect失敗；含外部圖片參照DOCX離線轉出1頁且不補抓；網路模式非none時程式拒絕啟動 |
| 預覽 | fixture與乾淨production前端：上傳後離開頁面，兩PDF仍自動ready；canvas非空白像素、分頁、翻頁／縮放／符合寬度／全螢幕、中文雙PDF下載、1366×1000及390×844、零外部請求／零pageerror |
| 權限 | 他人／admin不可代下載；來源、PPTX與PDF透過相同本人授權與lease；retry也限本人且active |
| 名稱／原件 | 原DOCX與PPTX不因PDF轉換改寫；原文件PDF沿原主檔名加_doc.pdf，簡報PDF沿自訂主檔名加_ppt.pdf |
| 重啟／卷 | 全新命名卷UID1000／0700、無host code bind；替換API容器後雙PDF SHA相同；renderer停止→API重啟同token→renderer恢復可完成 |
| 故障 | 逾時仍completed／PPTX可下載、預留釋放、明確兩份retry完成；測試只改專用DB的單筆deadline，不宣稱實等240秒 |
| 清理 | DOCX／PPTX／兩PDF到期均410，明確reconcile後所有檔案移除、warnings0、leases0；另有下載中不搶鎖及原300秒清理契約回歸 |
| 解析／恢復 | 主動JavaScript PDF拒絕；交易外解析時工作查詢正常；下載中延後發布；中斷.part清除重做、來源竄改拒絕、schema升級保留舊metadata及未知版本拒絕 |

依賴版本：renderer LibreOffice7.4.7.2，PDF.js5.4.624，pypdf6.4.0；Roboto5.3.0／Material Icons1.13.14／highlight.js11.12.0改成本地打包。npm audit報告專案48項弱點（2low／20moderate／22high／4critical），新增PDF.js與canvas未被列為受影響套件；沒有以npm audit fix --force擴大升級整個專案。仍需依環境安全維護政策更新renderer基底與套件。

乾淨API sha256:11935c80bebc1b8952b9c096bc5dded414134486ed662f1099baeea9edf21595；renderer sha256:7c74bda29674db79bd04663c15c628a9e01f2818db332aee2fbf62293a749503。來源HEAD6f8fe7b加明確本票白名單，629檔；release manifest SHA256 1e4aaf5f26ff7fdeec6074d21a672b34781ba5bfdd8c81ae9712388eb1f49edf。最後預覽畫布上限／切頁生命週期補修由最新Vite＋乾淨API驗收，舊API映像內前端尚不含該小修；使用者建置取目前來源，不把舊digest冒稱含未重建前端。

正式PPTX v1 SHA256仍fa0536eb7b9ee5b1643636d4f1a274e94d651df6debdb1316012bef07dbf0738，NotoSansCJK-Regular.ttc為b76b0433203017ca80401b2ee0dd69350349871c4b19d504c34dbdd80541690a；來源Office與範本未修改。

## 6. 限制與交接

不是Word／PowerPoint原生引擎，換行、字型、頁數、陰影及圖像效果須以實際文件核對；未承諾與Microsoft Office完全一致、長期soak或性能SLA。前次PowerPoint人工接受不推定本票PDF視覺已由使用者接受。原DOCX PDF可能保留來源原有外部網址文字／超連結，但預覽不執行外部連結；下載後使用者自己的PDF閱讀器行為不在本站控制內。

乾淨端到端採映像內報告router／bootstrap與合成身分，不冒稱重做完整業務main lifespan／SE2同步／正式反向代理驗收。未對目前業務DB執行migration、未重啟現有服務、未commit／push。使用者看過預覽後再決定提交與部署；既有其他未提交功能全保留。

原始安全證據在/tmp/dpt013-final-all-tests.log、/tmp/dpt013-clean-browser、/tmp/dpt013-fault-rehearsal.json、/tmp/dpt013-network-proof.json、/tmp/dpt013-image-audit.json。安全摘要及四張截圖另存忽略的驗證產物DPT-013前綴，不提交合成或客戶DOCX／PPTX／PDF。

已核對專用網路internal、API／PG無公開port，renderer為none且只有lo，三個容器無主機程式bind；兩個命名卷purpose=dpt013-isolated-test。清理前隨機schema／下載lease／待處理工作／queued或rendering PDF皆為0。已正常停止並移除dpt013-api／postgres／renderer、dpt013-tests網路、dpt013-report-files與dpt013-pdf-exchange測試卷；API日誌有Application shutdown complete。15174測試前端也以已核對cwd／命令／測試API的PID停止。驗證映像與安全暫存證據保留，未使用prune或刪除業務卷。

清理後與本票開始前保存的原五個業務服務container ID／StartedAt一致，暫存區為空、HEAD仍6f8fe7b，本票未提交。清理摘要為忽略產物DPT-013-cleanup.json。renderer兩個部署檔已加入窄範圍Git忽略例外，其餘tools仍忽略，避免後續提交漏掉必要映像來源。

初次驗收結束時主機磁碟可用約1.7GiB（97%使用率），此為當時快照，不代表後續使用者清理後的目前狀態。使用者下一次完整build前應先依環境政策準備足夠餘裕，不可用刪除資料卷處理。

## 7. 預設名稱與預覽故障補修

使用者回報PDF可下載但預覽持續失敗。唯讀檢查確認現有Nginx把pdf.worker的.mjs回為200 application/octet-stream；module worker有嚴格MIME檢查，因此重新整理頁面無法排除。已在nginx.conf補上.mjs的JavaScript MIME，並將該設定加入report_release.py的明確覆蓋清單，避免從HEAD匯出時漏掉未提交修正。實際服務未由本次作業reload或重建。

工作預設名稱改用DOCX主檔名；既有display_name為空或等於完整原文件名時，API與前端讀取時顯示主檔名，不批次回填DB。不同於原文件名的自訂名稱照原樣保留，包括自訂.docx；舊版沒有原文件名的工作仍保留原有提示。標題、選單與重新命名欄位一致，取消編輯會恢復原值。

123.docx預設雙PDF檔名為123_doc.pdf／123_ppt.pdf；簡報改為custom-name.pptx後，其PDF為custom-name_ppt.pdf，不影響原件。預覽新增「重新載入預覽」，只重讀已生成PDF，不送renderer重試；載入錯誤不再一律顯示一般工作操作錯誤。

補修驗證：

- 專用PostgreSQL的runtime回歸31項全數通過，含預設名稱、舊名稱讀取、本人授權、到期處理及雙PDF Content-Disposition／簡報改名。
- 前端完整工具測試32項先行通過；名稱編輯補修後相關10項、定向lint與最新production build再次通過。
- 新增reportPreviewNginx.browser.mjs，以真實Nginx1.25／正式設定及唯讀production前端驗證；只有API與合成身分被mock，不用測試伺服器代替靜態資源MIME。
- 真實worker回JavaScript MIME；先503再按重新載入可恢復、兩種PDF畫布非空白、桌面1366×1000／手機390×844無橫向溢出、零外部請求／零pageerror；下載名稱及位元組均核對，亦驗證舊名稱編輯與取消。
- 新匯出來源629檔；Nginx及全部覆蓋檔案與工作區一致、manifest SHA吻合，無.env／憑證／測試成品，無關API／routes仍取HEAD。初次驗收列出的映像digest及manifest不代表包含此次補修，部署須用目前來源重建。

安全證據：/tmp/dpt-preview-fix-runtime-tests.log、/tmp/dpt-preview-fix-final-build.log、/tmp/dpt-preview-fix-browser。以上均為隔離測試，不代表使用者文件已人工接受或現有業務服務已套用修正；本票仍未commit／push。

## 8. 審查第1、2項：PDF鎖定與發布等待補修

依使用者2026-12-04指示，先將原DPT-013與第7節補修提交為d93cebc，共43個相關檔案，不含既有任務API／資料模型／路由等無關修改，未push。第1至7節的未提交敘述屬當時紀錄，以本節與狀態列為目前交接狀態；下列新補修尚未提交。

1. PPTX發布完成後，worker可能仍持有原檔獨占鎖。PDF派送遇BlockingIOError時，改為保留queued並結束本輪，等待worker解鎖；不改為永久失敗、不新增交換請求或預留配額。
2. API的240秒deadline只用於尚無renderer結果。已完成的result.json／PDF若因本人下載持鎖而等候發布，保留原token與結果，解鎖後直接發布，不重轉、不重設期限；coordinator重啟也能接續。原工作到期仍優先拒絕發布並清理，不延長24小時期限。

新增三項專用PostgreSQL回歸：worker持鎖時雙PDF維持queued，解鎖後自動完成；原DOCX與PPTX持續有效下載跨過240秒並重建coordinator，原結果仍可發布、內容及配額／到期時間正確；結果已完成但工作到期時清除交換檔案與預留、拒絕下載並清理原件。前兩項均先在舊控制流重現失敗，再於修正後通過。跨deadline使用測試時鐘每次推進50秒並讀取一個位元組維持合法心跳，不宣稱實等240秒或重新驗證30分鐘串流。

完整runtime／storage共47項測試全數通過，82.148秒、0 skipped；定向IDE診斷與git diff --check通過。日誌為/tmp/dpt-pdf-lock-regression.log。本次沒有前端、DB結構或renderer協定變更，也沒有處理審查第3項範本標記碰撞、第4項高DPI畫布限制。使用隔離網路／專用暫存PG，不連現有業務DB、不部署／重啟現有服務。