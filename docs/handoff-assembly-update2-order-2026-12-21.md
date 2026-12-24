# 交接｜訂單配單調整起點｜2026-12-21

## 目前狀態

- 專案：`C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management`
- 目前分支：`Assembly-Update2-Order`，由 `Assembly-Update1-adjust` 的提交 `af8b1f9`（`feat: simplify assembly entry and protect assignment workflows`）建立。新分支尚無額外程式提交。
- 建立本文件前，工作樹只有未追蹤的 `.sheet-build/` 與 `docs/handoff-assembly-update1-2026-12-17.md`；本文件也是新檔，尚未提交。接手時先執行 `git status --short --branch`。
- 上一次完整本機測試為 `python -m pytest -q`，**71 passed**，發生在建立新分支之前。建立新分支後尚未修改程式。
- 現場組裝系統曾上線，但尚未取得現場已更新至 `af8b1f9` 或本次打包版的證據。現場 EXE、資料庫與流程狀態需另行核對。

## 上一階段已完成的本機修改

1. 組裝首頁左下角顯示發行版次；目前 `config.py` 的 `Config.APP_VERSION` 是 `Update1-adjust-1218`。換版時需更新此值並在新 EXE 上確認畫面顯示。
2. 組裝建立報工仍保留「組裝階段」欄位：一般四軸顯示但停用，選五軸才可選擇。選機型後，連號批次以製號格式顯示機型字首、年號、起始與結束流水號。年號由人員手動輸入一次，可在年號交接期間分別建立 17 或 18 年號的批次；起訖流水號沒有預設值，僅顯示「流水號」提示，也沒有數字上下調整箭頭。台數在填入範圍後自動計算。
3. 組裝首頁已移除左下「生產管理」入口；配單系統仍保留新訂單、訂單配單與入庫機台紀錄入口。組裝首頁仍有資料安全的立即備份入口。
4. 配單系統與中心高登錄共用獨立的進入密碼，預設 `12345`，可由 `ASSEMBLY_ASSIGNMENT_WORKFLOW_PASSWORD` 環境變數改寫。相關 GET／POST 路由在伺服器端攔截；回到系統選擇首頁後須重新輸入。舊管理密碼的頁面、設定與驗證已移除。
5. 前一份交接文件 `docs/handoff-assembly-update1-2026-12-17.md` 記錄 R／TTJ 系列尾座報工、整批掃描與資料保護背景；其分支、測試及打包狀態已過時，應以本文件的目前狀態為準。

## 打包與資料

- 曾在 2026-12-18 產出 `release\Update1-adjust-1218.zip`，並以獨立臨時資料庫啟動 EXE，確認組裝首頁顯示 `Update1-adjust-1218`、配單入口導向密碼頁。ZIP 不含資料庫。
- **該 ZIP 在移除組裝首頁「生產管理」區塊之前產出，因此不包含 `af8b1f9` 的最後一項首頁修改。** 若要交付本分支目前畫面，需重新打包與驗證。新分支進行訂單修改後，也應以新的版次名稱打包。
- 原始碼執行使用專案內 `instance\intjr.db`；EXE 預設使用 EXE 同層 `instance.assembly\intjr.db`，預設連接埠 `5001`。兩者及現場資料庫可能是不同資料。
- `build_exe.ps1` 會重建 `dist\TJRAssemblyAssignment`。該路徑目前已有 `instance.assembly\intjr.db`，不可在未確認備份的情況下以腳本覆蓋。上次以獨立的 `release` 輸出路徑打包；`release/` 已列入 `.gitignore`。現場更新時保留整個正式 `instance.assembly` 資料夾。

## 接下來處理訂單

使用者已指定新分支用於訂單配單調整，但尚未提供具體訂單畫面、操作步驟或預期結果。取得第一個可重現的問題後，先確認它涉及新訂單、訂單列表、配單、已完成／取消紀錄，或入庫機台；再檢查對應資料變更與回歸測試。不要用本機測試資料推斷現場訂單狀態。

主要位置：

- `templates/assignment_home.html`：配單系統首頁，含新訂單、訂單配單與入庫入口。
- `templates/order_new.html`、`templates/orders.html`、`templates/order_edit.html`、`templates/order_assignment.html`：訂單建立、查詢、編修與配單畫面。
- `templates/production_management.html`：噴漆完成入庫與可用機台。
- `app/routes.py`：`/assignment`、`/orders`、`/production-management`、`/center-height` 與配單密碼攔截。
- `app/services.py`：訂單、入庫、配單、取消與尾座配對的資料操作。
- `tests/test_core.py`：訂單及配單流程測試。

如需修改現場既有訂單、製號、配單或入庫紀錄，先以現場資料庫副本重現並驗證備份與影響範圍。不要直接以本機資料庫覆蓋現場資料。
