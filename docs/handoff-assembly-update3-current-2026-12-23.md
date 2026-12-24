# 組立配單系統交接｜Update3-WindowNoCMD-1223

## 本次交接範圍

專案為 Production-Management，目前分支為 `Assembly-Update3-EXCELImprot`。這次提交整理了本分支先前尚未提交的 Excel 歷史匯入、量測頁、訂單與配單調整、人員動向 API、TTJ 報工選單，以及 Windows 主機控制視窗。

最新試裝包為 `release/Assembly-Update3-WindowNoCMD-1223.zip`。使用者已在本機確認功能正常，後續將再討論細部修改。此包是 Windows 視窗模式，啟動時不會顯示 CMD，主機視窗標題為「組立系統」，版面參考校機系統。視窗提供手動備份與確認關閉。首頁版次為 `Update3-WindowNoCMD-1223`。

## 資料與功能現況

- 本機 `instance/intjr.db` 保存 2,091 筆原始 Excel 歷史列，其中 2,035 台已轉入正式機台資料。另有 988 張訂單、1,387 筆訂單明細、1,487 筆有效配單、6,945 格量測值。歷史報工與批次目前為空。
- Excel 歷史原始列由 `excel_history_row` 保存，正式機台由 `production_machine` 保存。原始列中沒有製號的 56 筆未建立正式機台。缺少完整型號的機台以「型號待確認」標示。
- 量測首頁依來源製造表工作表顯示機型群組，例如 AR-125、AR-170。點入後可在每頁 25 台的工作表逐列輸入並儲存，仍可看到完整型號。製造表可匯出。
- TTJ 建立報工的機型選單依機台尺寸分組。210／250／255 為同種機台，320 一組，400 及以上歸入 400 機台搭配墊高塊。125／170 仍放在其他尺寸。操作人員仍須選取完整機型，報工保存該機型。TTJ 製號都以 L 開頭，系統無法從製號推斷實際機型。
- `GET /api/portal/v1/active-work` 提供唯讀進行中組立報工。設定 `ASSEMBLY_PORTAL_SERVICE_KEY` 後以 Bearer 金鑰存取。人員使用建立報工時的組立人員，並依批次、機型、階段、人員和開始時間彙總。入口站須另行部署與設定相同金鑰。
- 本機 Excel 匯入資料不包含於 EXE 更新包。正式現場更新時應保留現場 `instance.assembly` 與設定，不要把開發機資料庫直接覆蓋現場資料庫。

## 程式位置

- `app/launcher.py` 與 `app.py` 管理 Windows 主機視窗與伺服器生命週期。
- `build_exe.ps1` 使用視窗模式打包，ZIP 名稱以 `Assembly-` 開頭，並取自 `Config.APP_VERSION`。
- `app/services.py` 管理報工、TTJ 選單分組、訂單、配單、備份及量測寫入。
- `app/portal.py` 與 `app/routes.py` 提供人員動向 API。
- `app/inspection.py`、`app/inspection_export.py`、`app/inspection_export_layout.py` 保存量測欄位與製造表版型。
- `app/import_excel_history.py` 為 Excel 歷史資料匯入工具，`app/replace_from_excel_history.py` 為本機資料轉正式機台的工具。重新執行前先備份並確認資料影響。

## 驗證與更新

最近打包流程執行 `python -m pytest -q`，結果為 86 passed。另確認打包後 EXE 的 Windows subsystem 為 GUI，程式包不含 SQLite 資料庫。使用者已回報功能正常。

Windows 主機停止舊版後，先備份原程式與現場資料，再更新程式檔。啟動新版後檢查首頁版次、TTJ 建立報工選單、量測頁、手動備份與關閉流程。若需入口站讀取報工，另外設定服務金鑰並測試 API。

## 後續待討論

使用者接下來要修改細部功能。進行修改前，先釐清具體畫面與資料規則，尤其 TTJ 實際機型、共用機台類別、墊高塊資訊如何影響訂單、配單及報表。此交接文件只記錄目前已實作狀態，尚未改寫既有歷史報工或訂單機型。
