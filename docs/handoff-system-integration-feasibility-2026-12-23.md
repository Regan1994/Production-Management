# TJR 組立配單系統｜跨系統串聯交接與可行性討論

## 目的

提供另一套軟體的開發者理解本系統目前的功能、資料來源與限制，作為雙方討論串聯的起點。另一套系統的功能、介面與資料模型尚未提供，以下方案均待雙方確認。

## 系統概況

本專案位於 Production-Management，使用 Python、Flask、SQLite、HTML 與 Excel。Windows 可執行 Python 或打包 EXE。預設服務埠為 5001，開發模式資料庫為 instance/intjr.db，打包預設為 instance.assembly/intjr.db，可由環境變數調整。實際現場版本與資料庫位置需確認。

主要用途為組裝報工、條碼開始與完成、成品入庫、噴漆登記、訂單配單、尾座配對、三次元量測及製造表匯出。程式主要位於 app/routes.py、app/services.py、app/db.py、app/inspection.py 與 app/inspection_export.py。

## 業務流程

1. 維護機型與製號字首，建立組裝批次及製號。五軸部分機型有旋、傾、尾、組階段。
2. 列印條碼，掃描 START 與 FINISH，更新報工狀態。符合完成條件的機台進入成品清單。
3. 登記噴漆完成後，符合條件的未配機台可配到訂單明細。尾座依中心高推薦與配對流程處理。
4. 量測頁依機型群組查詢與逐列編輯。機台保留完整型號，Excel 匯入群組依來源工作表，例如 AR-125、AR-170。
5. 查閱報表、稽核與匯出 Excel，支援 SQLite 備份與還原。

## 資料結構

| 資料表 | 用途與關聯 |
|---|---|
| model_master | 機型主檔，含名稱、代碼、字首及配對設定 |
| production_batch、job_run | 報工批次與逐台或數量報工，含狀態與開始完成時間 |
| barcode_record、scan_event | 條碼與掃描事件 |
| production_machine | 正式機台，以 product_serial 識別製號，關聯 model_master |
| sales_order、sales_order_line | 訂單表頭與機型需求數量 |
| machine_assignment | 機台對訂單明細的配單與解除歷史 |
| machine_pairing | 本體與尾座配對紀錄及中心高度快照 |
| machine_inspection_metric | 機台量測欄位與值；中心高度另存於 production_machine |
| excel_history_row | 原始 Excel 歷史列，保留工作表、列號及 JSON |
| audit_log、app_settings | 稽核與設定 |

跨系統建議以製號及訂單號搭配來源系統識別建立對照，內部整數 ID 僅在本庫有效。實際製號大小寫、唯一性、前置空白及跨廠重號規則需協議。中心高度以整數微米儲存，畫面顯示毫米，例如 190.002 mm 對應 190002。其他量測以文字儲存，欄位定義與驗證見 app/inspection.py。

## 目前本機資料狀態

2026-12-23 本機轉入 Excel 歷史資料後，共 2,035 台正式機台、988 張訂單、1,387 筆訂單明細、1,487 筆有效配單、6,945 格量測及 1,223 筆中心高度。原始歷史共 2,091 列，56 列沒有製號，未建立機台。548 台缺少原始完整機型，標示型號待確認。部分來源日期、客戶或單號為空。匯入訂單明細數量依原表同單號同型號的機台數推算，並非已驗證的原始需求量。

原有報工、訂單、配單及量測已清除後重建；Excel 未提供噴漆完成證據，匯入機台未自動登記噴漆。未驗證的數值格式仍保留於歷史 JSON。匯入不等於已補齊歷史報工或噴漆紀錄。正式部署狀態需另確認。資料備份保留於 instance/backups。

## 現有介面

- 網頁路由包含 /assembly、/production-management、/orders、/center-height、/tailstock-pairing、/reports。
- POST /api/scan 接受 JSON 的 payload、operator_name，會實際更新報工狀態。回傳 result、message、event_id、scanned_at；成功或重複掃描通常為 HTTP 200，無效為 400。
- 例如 {"payload":"條碼內容","operator_name":"操作人員"}。條碼需由系統產生並符合驗證規則。
- 其他操作多為 Flask 表單路由，依瀏覽器工作流程與登入狀態運作。現階段未提供完整的機台、訂單、量測整合 API。
- 配單與量測等頁面使用工作流程密碼與 session。現有掃描介面不可視為已具備跨系統身分驗證。現行預設網路設定僅適合可信任區域網路，正式串聯需另外設計驗證與授權。

## 可行方案

| 方案 | 適用情境 | 主要限制 |
|---|---|---|
| Excel 或 CSV 交換 | 初期批次核對、低頻匯入匯出 | 延遲、人工處理、需防重及處理更新 |
| 唯讀 HTTP API | 另一套查詢機台、量測、配單狀態 | 需新增 API、驗證與分頁 |
| 雙向 HTTP API | 訂單下發、配單或狀態回傳 | 需定義資料權責、衝突、重試與稽核 |
| 直接讀 SQLite | 維運分析或離線資料副本 | 與內部結構耦合，須處理鎖定與版本；避免跨系統直接寫正式庫 |

建議先確認需求，再以唯讀 API 小範圍驗證。需要寫入時透過服務層執行既有驗證與交易，避免繞過配單數量、機型一致性、噴漆狀態與尾座配對限制。

## 初步交換欄位

| 對象 | 建議欄位 |
|---|---|
| 機台 | source_system、product_serial、model_code、model_name、inspection_group、completed_at、painted_at |
| 訂單 | order_no、customer_name、expected_ship_date、model_code、required_qty |
| 配單 | product_serial、order_no、model_code、assignment_status、assigned_at |
| 量測 | product_serial、metric_key、value、unit、measured_at、updated_at |
| 報工 | batch_id、job_run_id、product_serial、assembly_stage、status、started_at、finished_at |

以上為建議契約，尚未實作。空值代表未知，需區分清除值與未提供欄位。日期時區、單位、版本及更新語意需雙方定義。

## 建議驗證流程

1. 確認另一套軟體的技術架構、部署位置、資料庫及 API 能力。
2. 決定訂單、機型、製號、量測及配單的主責系統。
3. 以測試資料驗證查詢與欄位對照，特別處理待確認型號與重複製號。
4. 若需寫入，設計驗證、權限、冪等鍵、版本衝突、錯誤回報、重試與稽核。
5. 測試新增、修改、取消、重送、斷線及資料不一致情境。
6. 在測試資料庫驗收並備份後，再規劃正式切換與回復。

## 請另一套系統協助確認

- 系統名稱、技術與部署方式為何？
- 希望交換哪些資料，方向與頻率為何？
- 哪一套系統負責建立訂單、機台及配單？
- 是否需要即時同步、離線作業或人工核准？
- 是否已有 API 文件、測試環境及資料識別規則？
- 如何處理歷史資料、待確認型號與狀態衝突？

## 交接範圍

本文件依目前本機程式與資料狀態整理。尚未與另一套軟體建立連線，亦未驗證對方介面。交接時請勿附正式資料庫、密碼、密鑰或客戶明細，測試使用去識別化樣本。
