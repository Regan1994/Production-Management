# 交接｜組裝流程與尾座報工調整｜2026-12-17

## 先讀

組裝系統已在現場伺服器上線，但本文件所述的**組裝入口與尾座報工調整目前只在本機原始碼**。尚未重新打包、部署到現場或使用現場資料庫驗收。請勿把本機畫面或測試通過當成現場已更新。

工作以組裝流程穩定為優先。配單與中心高共用同一個 EXE，但現場目前沒有完整配套電腦；除非有直接相關故障，先不要擴充其流程。

## 版本與工作樹

- 專案：`C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management`
- 目前分支：`Assembly-Update1-adjust`，從 `codex/center-height-pairing` 的提交 `49aa21a`（`feat: stabilize assembly and production workflows`）建立。該提交已包含本文件以下的程式修改。
- 建立本交接文件前，`git status --short --branch` 只顯示未追蹤的 `.sheet-build/` 工具資料。**本交接文件本身是新檔，尚未提交**；下次接手先重新查看 `git status`。
- 最後一次完整本機測試：`python -m pytest -q`，`70 passed`。沒有針對這次修改重新執行 PyInstaller 打包。
- 本機原始碼啟動使用 `instance\intjr.db`；打包 EXE 使用 EXE 同層 `instance.assembly\intjr.db`。預設連接埠 `5001`。現場 EXE 與資料庫版本尚未核對。

## 已確認的現場規則

1. 進入「組裝作業」先顯示原本首頁，保留建立報工、掃描、報表與管理入口。按「建立新報工」後才進入「四軸／五軸」或「尾座」的選擇頁；尾座再選 R 系列或 TTJ 系列。組裝頁面維持紅色系，包含上方導覽列。
2. R 系列包含 RT、RTA、RTH，組裝後才噴漆。建立批次仍依年份、起始與結束流水號產生連續製號。
3. TTJ 系列包含 ATTJ（氣壓）、HTTJ（油壓）、TTJ（手動）。TTJ 本體先打完整製號，再送噴漆；噴漆完成的順序不固定，領料組裝時才依訂單決定最後機型。轉成 ATTJ／HTTJ／TTJ 後，製號原樣保留。
4. TTJ 系列只在組裝人員拿到**已噴好漆的本體**時建立報工。選一種最後機型與一位組裝人員，將實際領到的完整製號填入最多 30 個編號格；空格可留白。只有第 1、2 格顯示製號範例。系統依非空格計算台數，檢查同批重複及資料庫既有製號。
5. TTJ 同一批仍只產生一張 60×60 mm START／FINISH 條碼標籤，掃描時整批開始、整批完成。標籤空間不足以列出 30 個製號，超過 6 台時標籤僅顯示前三個製號與總台數；列印預覽顯示完整清單。最近批次亦保留完整製號清單。
6. TTJ 批次 FINISH 後，其完成機台直接標為「已噴漆」，可進後續入庫／配單。系統記錄的日期是**組裝完工時確認已噴漆的日期**，不是實際噴漆日；畫面有說明。R 系列及四／五軸仍沿用組裝後登記噴漆的流程。

## 主要程式位置

- `app/routes.py`：`/assembly` 首頁、`/jobs/type` 組裝類型選擇、`/jobs/tailstock` 尾座系列選擇，以及 `/jobs/new`、`/jobs` 建立報工。
- `app/services.py`：機型分組、`create_serial_list_batch`、批次條碼、掃描、`confirm_prepainted_batch`。ATTJ 已納入尾座判定與配對查詢；舊機型名稱 `RTH255` 也歸入 R 系列。
- `templates/index.html`、`templates/assembly_selector.html`、`templates/tailstock_job_selector.html`、`templates/job_new.html`：首頁與建立報工畫面。
- `templates/print_batch.html`、`templates/batches.html`：列印預覽與最近批次製號顯示。
- `templates/base.html`、`static/app.css`、`static/assembly-selector.css`：組裝頁紅色主題及 30 格版面。
- `tests/test_core.py`：入口、機型分流、不連號批次、重複攔截、整批掃描、已噴漆狀態、30 台上限與標籤摘要測試。

## 更新現場前

1. 先確認現場正在執行哪個 EXE、版本、資料庫路徑及連接埠；核對現場機型名稱與製號。特別確認 ATTJ／HTTJ／TTJ 實際製號格式，以及現場是否已有同製號資料。
2. 使用現場資料庫的**副本**走一次 TTJ 五台不連號製號：建批、列印、掃 START／FINISH、最近批次、報表、已噴漆狀態及後續入庫／配單。另驗證 R 系列連號及一般四／五軸未受影響。
3. `build_exe.ps1` 會重建 `dist\TJRAssemblyAssignment`；不要在唯一存有正式 `instance.assembly\intjr.db` 的位置打包。現場更新前先驗證備份，更新時保留整個正式 `instance.assembly` 資料夾，避免用乾淨打包資料庫覆蓋現場資料。
4. 現場既有錯誤年碼（例如 `B27-*`）與正式批次若需修改，先核對實體標籤及關聯資料，不要直接批量改號或刪除。

更早的現場上線背景、資料保護與已知風險見 `docs/handoff-assembly-live-2026-12-17.md`。本文件以目前分支與本次組裝調整為準。
