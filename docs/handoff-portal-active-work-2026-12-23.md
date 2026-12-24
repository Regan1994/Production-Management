# 組立配單｜人員動向 API 交接

## 已完成

新增唯讀 GET /api/portal/v1/active-work。服務金鑰由環境變數 ASSEMBLY_PORTAL_SERVICE_KEY 設定，未設定或 Bearer 金鑰錯誤回傳 401。成功回傳 JSON 與 Cache-Control: no-store。資料庫或資料格式異常回傳 503。

入口站伺服器以 Authorization: Bearer <服務金鑰> 呼叫。金鑰由部署者透過安全管道分別設定，勿提交 Git、寫入日誌或傳至瀏覽器。正式部署應限制來源 IP 並使用 HTTPS。

## 回應範例

```json
{
  "items": [
    {
      "person": "測試人員乙",
      "model": "TEST-125",
      "quantity": 3,
      "stage": "組",
      "started_at": "2026-12-23T01:30:00+00:00"
    }
  ],
  "updated_at": "2026-12-23T02:00:00+00:00"
}
```

無進行中報工時 items 為空陣列。時間使用 UTC ISO 8601。人員來自 job_run.operator_name，依批次、機型、階段、人員與開始時間分組。具製號的逐台紀錄各計一台，無製號的數量型紀錄使用 planned_qty。僅讀取 started 且尚未完成、批次未取消的資料。

## 驗證

執行 python -m pytest -q -p no:cacheprovider，86 項測試通過。新增測試涵蓋金鑰未設定、錯誤金鑰、空結果、分組數量、取消批次、完成與未開始紀錄、UTC 轉換、異常資料及查詢不修改資料庫。

## 部署狀態

程式已在開發專案完成，尚未打包或更新現場服務。正式切換前請各系統獨立備份，設定各自金鑰，從入口站伺服器驗證 API，再啟用 30 秒輪詢。現有資料庫時間若無時區，依本系統既有 UTC 記錄慣例處理。
