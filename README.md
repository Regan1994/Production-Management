# TJR組立配單系統

組裝、入庫與訂單配單使用的 Flask + SQLite 系統。伺服器預設監聽可信任的區域網路 `0.0.0.0:5001`；主機本機可使用 `http://127.0.0.1:5001/`，同網路電腦可使用 `http://192.168.0.187:5001/`。

## 啟動

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py app.py
```

主機本機瀏覽器開啟 `http://127.0.0.1:5001/`；現場其他電腦開啟 `http://192.168.0.187:5001/`。資料庫位於 `instance.assembly/intjr.db`，備份位於 `instance.assembly/backups/`。

可用下列環境變數調整部署設定：

- `ASSEMBLY_ASSIGNMENT_DATA_DIR`：資料庫與備份資料夾。
- `ASSEMBLY_ASSIGNMENT_HOST`：監聽位置；預設 `0.0.0.0`。
- `ASSEMBLY_ASSIGNMENT_BROWSER_HOST`：主機自動開啟瀏覽器的位置；預設 `127.0.0.1`。
- `ASSEMBLY_ASSIGNMENT_PORT`：連接埠；預設 `5001`。
- `ASSEMBLY_ASSIGNMENT_SECRET_KEY`：正式環境應設定的隨機密鑰。
- `ASSEMBLY_ASSIGNMENT_WORKFLOW_PASSWORD`：配單系統與中心高登錄的進入密碼；未設定時為 `12345`。

伺服器部署時，資料庫應放在伺服器本機磁碟，不要放在共享網路磁碟或同步資料夾。Windows 防火牆只需對可信任的私人網路開放 TCP `5001`。

## 測試

```powershell
pytest -q
```

## 組裝首頁版次

組裝首頁左下角顯示目前發行版次，文字統一設定在 `config.py` 的 `Config.APP_VERSION`。每次更換發行版次或重新交付現場版本時，將此值更新為「分支名稱（省略 `Assembly-` 前綴）-月日」；例如 `Assembly-Update1-adjust` 在 12 月 17 日的版次為 `Update1-adjust-1217`。完成打包並更新現場 EXE 後，應以現場組裝首頁左下角的版次確認載入的是新程式。

配單系統與中心高登錄使用獨立密碼。從首頁進入或直接輸入相關頁面網址都會要求輸入密碼；返回系統選擇首頁後需重新解鎖。組裝作業仍可直接進入。
舊的管理密碼與啟停設定已移除，組裝報表、主檔及系統設定不再使用該密碼。

## 重要設計

- 新產品只需由機型主檔提供製號字首；產品製號在建立報工時依年份、起始與結束流水號直接產生，畫面會自動顯示台數。舊機台主檔資料僅供歷史資料相容，不列入新流程。
- 整批模式使用短 Code128 內容 `I1S/F + batch_token + checksum`；完整 batch、機型與機台資料留在 SQLite，讓條碼維持接近現場短標籤尺寸。
- 每個新產品批次列印一張 60×60 mm 標籤，內含開始與結束兩個條碼；掃描後同步更新批次內所有 job_run，報表仍保留逐台明細。舊批次仍可依原設定使用逐台模式。
- 所有寫入集中在 service layer；歷史報工保存名稱、代碼、機台編號與語意 snapshot。
- 系統包含報表 Excel、備份驗證、掃描事件與稽核紀錄的基本實作。
- 報表會依目前篩選條件統計每位組裝人員的組裝數量、各狀態數量與完成率；Excel 匯出包含「員工統計」及「明細」工作表。
- 上方「清除資料」提供除錯用分類清除，執行前會先建立完整 SQLite 備份；正式資料也會依所選分類清除。

## 分階段實作紀錄

- Phase 0：專案骨架、啟動、SQLite、決策紀錄。
- Phase 1：資料表、外鍵、索引與設定。
- Phase 2：機型主檔、舊機台資料相容與 `unknown`／`asset`／`serial` 設定。
- Phase 3：報工批次、產品製號連號與 snapshot。
- Phase 4：Code128 payload、條碼 SVG 與 60×60 mm 標籤列印版面。
- Phase 5：USB HID Enter 輸入、狀態機、冪等掃描與 scan_event。
- Phase 6：日期與條件篩選、單一工作表 Excel 明細匯出。
- Phase 7：SQLite 備份與完整性驗證；稽核紀錄。
- Phase 8：Windows 文件、測試與驗收清單。

