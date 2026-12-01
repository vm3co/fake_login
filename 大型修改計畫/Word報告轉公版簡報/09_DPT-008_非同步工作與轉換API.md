# DPT-008 非同步工作與轉換 API

| 項目 | 內容 |
| --- | --- |
| 狀態 | 後端與隔離驗證完成，納入本次授權提交；未部署/啟用；見[驗收與操作紀錄](19_DPT-008_驗收與操作紀錄.md) |
| 依賴 | DPT-006、007 |
| 需求基準 | [主計畫](00_主計畫.md)第 8、9 節 |
| 後續 | DPT-009 |

## 目標與範圍

以報告專用ReportRuntime/report_jobs接入上傳、排隊、轉換、取消、狀態與下載。依使用者核准採預設1件及可設定併發，不修改任務同步；不使用JobRun/JobQueue或共用同步名額。

## 交付與契約

- 擬定並固定 API：POST /api/report-presentations、GET /api/report-presentations/{job_id}、POST /api/report-presentations/{job_id}/cancel、GET /api/report-presentations/{job_id}/download；實作時確認與現有路由無衝突。
- 所有端點共用後端角色及 owner 驗證；上傳成功回傳 202 與 job_id，不等待整份轉換完成。
- 允許所有有效非 platform_admin 使用者含客戶；僅本人可操作，admin 不具有跨 owner 權限。既有通用工作 API 亦須隔離他人的本功能結果。
- 狀態為queued/running/awaiting_confirmation/completed/failed/cancelled/expired/missing；running階段細分parsing/generating/publishing，擷取檢查包含在parsing，不顯示虛構進度。不驗證報告內容邏輯，不改變既有JobRun狀態契約。
- 新增本人缺漏確認端點 POST /api/report-presentations/{job_id}/confirm，綁定來源/解析版本及缺漏清單，具重複確認防護；不同版本不得沿用舊確認。
- 待確認立即釋放本功能執行名額，拒絕繼續可取消，逾期自動清理；確認後取得新序號重新加入 FIFO，不重複發布成品。
- 本功能預設同時1件，REPORT_PRESENTATION_CONCURRENCY僅允許1或2；DB設定與各worker環境必須一致，跨worker交易鎖計數強制上限。queue_position是目前可執行等待工作中從1起算的名次，ahead_count=queue_position-1；處理中及待確認回傳空順位，不算入等待名次。調整不影響任務同步，禁止執行中直接改值。
- 後端重算並回傳本人順位，其他使用者開始/取消或工作恢復後可刷新；僅回傳名次/件數，不回傳他人身分或檔名，不承諾完成時間。
- 狀態回傳僅含階段、安全摘要、範本/契約版本、時間及可下載性，不含解析全文或任意路徑。
- 不借用 sendtask_uuid 或建立假任務；若工作系統存在任務專屬假設，作最小相容擴充並測試其他 job type。
- 受限子程序承載不可信文件解析與生成，設 wall-time、CPU/記憶體及併發上限；取消/逾時須終止子程序樹並確認退出後清理。
- 固定重試與重複提交政策，崩潰重領不得重複發布；狀態更新與 artifact 發布間有可對帳的恢復規則。
- Nginx/API/工作層限制一致；不得因增加上傳限制而無限制擴大其他路由。
- 接入DPT-007 ReportStorage，不另建公開檔案路徑或略過owner/worker token。真實身分有效性由認證層確認，storage_id與報告專用job_id對應僅由伺服器建立，owner_type+owner_id不得由前端指定。customer需額外查核唯一有效CustomerAcct，以customer_uuid正規化owner，不能沿用共用母帳號UUID。
- 每300秒呼叫清理/對帳並處理安全warnings；awaiting_confirmation逾期或queued超過工程初始24小時會清理，重新確認以新queued_at/序號入隊。儲存鎖過期不代表可直接殺程序或刪檔，worker必須保留檔案租約直到解析/生成子程序樹真正結束。
- DPT-007僅保存來源、parse_revision及安全missing_items，不持久化完整解析結果。重新解析產生新revision時，必須明確核對原來源/缺漏清單並維持確認綁定，不可將舊確認無條件套到新結果或再次發布不同缺漏成品。
- 儲存層DB交易包含檔案雜湊/清理等同步操作，接HTTP/worker時需量測並避免長工作阻塞事件迴圈；本票須處理連線池、鎖等待、取消/斷線及實際串流下載的timer/租約釋放，不能以async宣告當成資源隔離。

## 錯誤處理

定義格式錯誤、超限、忙碌、無權限、範本故障、逾時、取消、到期與儲存故障的 HTTP/工作錯誤對照；擷取缺漏使用待確認流程而非內容邏輯錯誤。安全/格式故障不可確認略過。取消與成功同時發生時有唯一終態，不發佈取消後的成品。

## 驗收與回歸

- 真實隔離佇列/儲存端到端驗證 upload -> status -> download，以及取消、重啟、逾時及限制。
- 確認 HTTP request 不承載長工作；API 仍可回應，程序限制實際生效而非只設定 async。
- 回歸現有 JobRun 列表、認證、同步及其他工作類型，不觸發正式同步或操作正式 DB。
- 半成品與跨 owner 工作不可下載，所有新工作均使用正式資源定位。
- 驗證跨worker預設單件及設定2件限制、FIFO順位刷新、待確認釋放名額、確認後排隊、重複/過期確認與匿名件數回傳，不因工作待確認阻塞所有使用者。

## 完成證據

API schema、狀態轉移圖、工作/發布恢復策略、隔離整合測試、限制與取消證據、所需 schema 變更說明。

本票新增23項，加上原有173項，共196項無略過通過；既有認證/帳號/JobRun API另11項通過。明確migration、1/2併發設定、Nginx與Compose檢查通過；實際範圍與未驗證門檻以[操作紀錄](19_DPT-008_驗收與操作紀錄.md)為準。未開始009前端，不執行正式migration或重啟。