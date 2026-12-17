# 新視窗交接｜TJR組立配單系統｜2026-11-20

請先閱讀本文件，以及 `docs/handoff-assembly-assignment-2026-11-20.md`，再討論或修改專案。使用者目前要先收集現場回饋；除非明確要求，請勿大幅擴充功能，也不要整合校機或包裝系統。

## 專案位置與 Git

- 專案目前已由原本的 `大姊文件優化` 手動重新命名為：
  `C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management`
- 上次確認的工作分支：`Prodution-update2-document`
- 已推送的最後提交：`c3630c0 feat: add assembly and order assignment workflows`
- 本次以下功能與部署設定尚未提交或推送。
- 資料夾重新命名後，這個 Codex 工作階段以 Git 查詢新路徑時遇到 Windows `Permission denied`；下次請先在一般 PowerShell 或新的工作區確認 `git status --short --branch`，不要 reset 或覆蓋既有檔案。

## 本次新增：機台備註

使用者決定先採「備註提醒」模式，不阻擋人工配單。

- 在「入庫機台紀錄」選定機型後，每台可輸入、修改或清空機台備註（最多 200 字）。
- 備註會顯示在訂單配單的機台勾選區，以及自動配單確認視窗。
- 備註僅作提醒，例如「高度精度待確認」；機台仍可由人員手動配單。
- `production_machine.note` 是新的可空欄位；資料庫 migration 版本為 `12`，既有資料庫啟動後會自動補欄位。

主要修改檔案：

- `app/db.py`
- `app/services.py`
- `app/routes.py`
- `templates/production_management.html`
- `templates/order_assignment.html`
- `static/app.css`
- `tests/test_core.py`

## 伺服器部署設定

使用者的既有伺服器為 `192.168.0.187`：

| 系統 | 連接埠 | 網址 |
|---|---:|---|
| 校機系統 | 5000 | `http://192.168.0.187:5000` |
| 組裝配單系統 | 5001 | `http://192.168.0.187:5001` |
| 售服系統 | 8080 | `http://192.168.0.187:8080` |

組裝配單系統目前已比照校機系統改為：

- 預設監聽 `0.0.0.0:5001`。
- 主機本機瀏覽器使用 `127.0.0.1:5001`。
- 可透過 `ASSEMBLY_ASSIGNMENT_HOST`、`ASSEMBLY_ASSIGNMENT_BROWSER_HOST`、`ASSEMBLY_ASSIGNMENT_PORT` 覆寫。
- 資料目錄可用 `ASSEMBLY_ASSIGNMENT_DATA_DIR` 指定；仍相容舊的 `INTJR_DATA_DIR`。
- 正式環境應設定 `ASSEMBLY_ASSIGNMENT_SECRET_KEY`。
- SQLite 資料庫必須留在伺服器本機磁碟，勿放在共享網路磁碟或同步資料夾。

相關檔案：`config.py`、`app.py`、`README.md`、`build_exe.ps1`。

## 已建立的 EXE 套件

已成功建立並驗證資料夾版 PyInstaller 套件：

```text
C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management\dist\TJRAssemblyAssignment\
├─ TJRAssemblyAssignment.exe
├─ templates\
├─ static\
└─ instance.assembly\
   ├─ intjr.db
   └─ backups\
```

- 打包腳本：`build_exe.ps1`。
- 本次打包先執行測試，結果 `57 passed`。
- EXE 已實際短暫啟動驗證：`http://127.0.0.1:5001/` 回傳 HTTP 200，並確認 `TJR組立配單系統` 首頁、CSS 與 JS 可載入。
- 打包名稱已從 `INTJR` 改為 `TJRAssemblyAssignment`。
- 打包腳本已改用系統暫存目錄跑 pytest，以避開專案內舊 `.pytest-tmp` 的 Windows 檔案鎖定問題。

## 下次部署步驟

1. 將整個 `dist\TJRAssemblyAssignment` 資料夾複製到伺服器 `192.168.0.187`；不可只複製 EXE。
2. 在伺服器上保留該資料夾的 `instance.assembly\`，它保存 SQLite 資料庫與備份；後續更新版本時不得覆蓋正式的 `instance.assembly\`。
3. 在 Windows 防火牆的私人網路允許 TCP `5001`。
4. 啟動 `TJRAssemblyAssignment.exe`，從伺服器測試 `http://127.0.0.1:5001`，再從另一台內網電腦測試 `http://192.168.0.187:5001`。
5. 確認後再決定是否需要建立 Windows 開機自動啟動；目前尚未建立服務或排程。

## 尚未處理的業務議題

- 訂單需求 3 台、目前僅配到 2 台時的狀態及是否允許分批交機：使用者說下週再思考，目前不要實作。
- 新系統上線時的舊庫存：建議後續設計受控「期初庫存匯入」，但尚未實作。
- 有品質問題的庫存目前以「機台備註」提醒；尚未建立禁止配單、返工或報廢狀態。

