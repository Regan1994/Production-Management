# 交接｜Assembly-Update3-EXCELImprot｜2026-12-22

## 專案狀態

- 專案位於 `C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management`。
- 目前分支 `Assembly-Update3-EXCELImprot`，基底提交 `af8b1f9`。
- 修改尚未提交。接手先執行 `git status --short --branch`，保留既有修改、未追蹤檔案與 `.sheet-build/`。
- 最近完整測試 `python -m pytest -q -p no:cacheprovider` 為 83 passed。

## 本次完成

- 量測主頁顯示製號、機型、客戶、單號、完成日期，每頁 25 台。
- 點機型進入同機型工作表，可直接 KEY、查閱及逐列儲存。支援 Tab 換欄、Enter 移至下一列同欄，離開未儲存資料時提醒。
- 「盤面與轉台背面平行度」與「中心孔偏擺量」開放手動輸入。分割精度名稱已更新。
- 原始 Excel 製造表匯出維持既有版型。另有 Excel 歷史匯入資料查閱頁。

## Excel 試匯入結果

- 來源為 `E:\2026年製造表.xlsx`。已核對 29 張工作表的量測欄位與順序。
- 已清除本機原有量測值並執行匯入。組裝報工、訂單及配單紀錄保留。
- 原表共 2,091 筆非空白列存入 `excel_history_row`，包含原表已編列但資料尚未填齊的製號。
- 本機已有對應的 10 台機台，匯入 28 格量測值。其餘 2,081 筆僅存於歷史資料，可由量測主頁的「查看 Excel 歷史匯入資料」查閱。
- 尚未為無對應的歷史製號建立組裝機台、訂單或配單。歷史查閱頁為唯讀，現行製造表匯出不會包含這些僅存歷史資料的製號。
- SQLite `integrity_check` 為 ok，`foreign_key_check` 無異常。

## 備份與復原

- 匯入前完整備份為 `instance/backups/intjr_pre_excel_import_20261222_141133_815994.db`，備份完整性檢查正常。
- 若需整庫復原，先停止應用程式並另外備份目前資料庫，再以 SQLite 備份機制將上述備份還原至 `instance/intjr.db`。整庫復原會一併回退備份後的其他異動，需先確認現場資料。
- Git 分支無法還原 SQLite 資料。請保留備份檔。

## 程式位置與後續

- `app/import_excel_history.py` 提供匯入預檢與執行。省略 `--apply` 僅預檢，加入後會清除現有量測值並重建歷史匯入資料。再次執行前須另做備份。
- `app/inspection.py` 管理機型與欄位，`app/inspection_export_layout.py` 保存原表版型。
- `templates/center_height_sheet.html` 為機型工作表，`templates/center_height_history.html` 為歷史查閱頁。
- 後續可確認歷史製號是否要正式納入機台清單、如何對應客戶與單號，以及是否納入完整製造表匯出。
- 本次尚未重新打包或部署。正式更新前備份現場資料庫並保留現場設定。
