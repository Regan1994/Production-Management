# 交接｜Assembly-Update2-CMM｜2026-12-21

## 專案狀態

- 專案位於 `C:\Users\TJR_\Documents\ChatGPT\組裝配單系統\Production-Management`。
- 分支為 `Assembly-Update2-CMM`，基底提交為 `af8b1f9`。本次修改尚未提交。
- 接手先執行 `git status --short --branch`。保留既有未追蹤文件及 `.sheet-build/`。
- 最近完整測試 `python -m pytest -q -p no:cacheprovider` 為 80 passed。

## 本次完成

- 三次元中心高頁改為寬幅唯讀清單，點機型進入單台編輯。量測不要求噴漆完成。
- 四軸在組裝 FINISH 後出現。五軸在「組」階段 FINISH 後出現。MTHR 屬五軸，現場為四軸半，組裝報工沿用標準四軸單階段。
- 量測分類分為四軸、五軸、尾座。系列依英文排序，其他固定最後。
- 「盤面與轉台背面平行度」及「中心孔偏擺量」標示為校機資料，三次元不可修改。校機尚未連動，待後續建立資料來源。
- 加入製造年度與系列獨立匯出。可選全部或單一系列。匯出參照 2026 製造表的 29 張工作表名稱、欄位順序及寬度，列出該年度已建立製號，未量測留白。保修卡號目前沒有資料來源，留白。
- 修正啟動時舊製號唯一索引與五軸多階段紀錄衝突。已用資料庫副本驗證啟動、資料筆數及外鍵。

## 主要位置

- `app/inspection.py` 管理分類、欄位與系列。
- `app/inspection_export.py`、`app/inspection_export_layout.py` 管理 Excel 匯出。
- `app/services.py`、`app/db.py` 管理量測儲存與資料遷移。
- `templates/center_height.html`、`templates/center_height_machine.html` 為清單及單台編輯頁。
- `tests/test_core.py` 包含量測、分類、匯出與重啟回歸測試。

## 資料與後續

- 本機 `instance/intjr.db` 與現場資料庫可能不同。啟動修正前已備份至 `instance/backups/intjr_pre_cmm_migration_20261221_160502_a8fef0.db`。
- 原始 `E:\2026年製造表.xlsx` 僅供版型參考，舊量測資料尚未匯入。
- 後續確認各系列量測欄位，補齊尚無專屬模板的系列，規劃校機數值依製號連動及舊表匯入。
- 尚未為本分支重新打包或部署。交付前更新版本字串，使用獨立輸出目錄打包並驗證。保留現場 `instance.assembly`，更新前備份正式資料庫。
- 上一階段背景見 `docs/handoff-assembly-update1-2026-12-17.md`。訂單調整已暫緩。
