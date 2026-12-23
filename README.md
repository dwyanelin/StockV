# StockV — LINE 跨市場股票與期貨查詢機器人

在 LINE 聊天（含群組）輸入簡單指令，立刻取得深色專業圖表、三大法人與集保籌碼、以及基本面與資券分析，零登入、免切換 App。

<p>
  <b>加好友：</b>LINE ID <code>@564vgteu</code>（帳號名稱 StockV）
</p>

## 指令

| 指令 | 功能 | 範例 |
|------|------|------|
| `#` + 代號/名稱 | 極速報價卡（私訊可直接輸入代號/股名/期貨） | `#2330`、`#台積電`、`#台指期`、`#BTC` |
| `P` + 代號/名稱 | 當日即時走勢圖（含分時量；期貨自動切換日/夜盤） | `P2330`、`P創意期`、`P台股`、`P外匯` |
| `K` / `KW` / `KM` + 代號/名稱 | 日 K（6月）/ 週 K（2年）/ 月 K（5年） | `K2330`、`KW台積電`、`KMAAPL` |
| `T` + 代號/名稱 | 三大法人買賣超（上市 / 上櫃 / 大盤）＋集保大戶與股東人數週變化 | `T2330`、`T元太`、`T台股` |
| `D` + 代號/名稱 | 歷年股利政策與預估殖利率 | `D2330`、`D0050`、`DAAPL` |
| `F` + 代號/名稱 | 基本面（估值 / ROE / EV/EBITDA / 月營收 / 資券餘額、推估融資成本與維持率） | `F2330`、`F玉晶光`、`FAAPL` |
| `help` / `指令` | 顯示使用說明與快捷按鈕 | |

- **跨市場全商品覆蓋**：支援台股上市/上櫃/興櫃代號與中文股名（含無歧義公司簡稱自動對應，如 `星宇`、`京元`；私訊輸入重名前綴時自動顯示一鍵選股卡）、期交所 **380+ 檔期貨**（大小微台、電子/金融期、個股期與小型個股期，如 `創意期`、`小台積電期`、`JBFFF`，日夜盤自動切換）、大盤（`台股`）、美股、國際指數與美股期貨（`SOX`/`SP500`/`NASDAQ`/`NQ`）、匯率（`外匯`/`USD/TWD`/`日圓`）、原物料（`黃金`/`原油`）與加密貨幣（`BTC`/`ETH`）。
- **一鍵切換與群組友善**：卡片底部提供一鍵切換按鈕（走勢 / 日K / 週K / 月K / 法人 / 股利 / 基本面），點擊後以公開指令送出、群組互動透明；群組中只有符合指令格式的訊息會觸發回覆，未知中文詞彙保持靜默不干擾正常聊天。
- **市場慣例忠實度**：台股與台指紅漲綠跌、美股與國際商品綠漲紅跌；當日走勢線以昨收價為基準雙色無縫切換，並完整收錄台股 `13:30` 收盤集合競價。

## 系統架構

```
LINE 用戶 → LINE Platform → Cloud Run (FastAPI, asia-east1, max-instances=1)
                              ├─ /webhook   LINE 事件入口（驗簽 → 限流與分級快取 → 解析指令）
                              ├─ /charts/*  本地開發／降級用圖表 PNG 端點
                              └─ /          健康檢查
                         ↳ Google Cloud Storage
                              ├─ gs://stockv-linebot-charts/charts/*.png  圖表靜態託管（us-west1，保留 7 天自動清除）
                              └─ gs://stockv-linebot-data/tdcc_latest.json 集保大戶股權分散週快照（每週六台灣區 Cloud Build 同步）
資料來源：Yahoo Finance（台/美股價與估值）、TWSE / TPEx OpenAPI（台股名錄、三大法人、估值、月營收、資券）、
         期交所 TAIFEX MIS（380+ 期貨即時報價與 1 分 K）、FinMind（融資 FIFO 成本與維持率推估）、集保結算所 TDCC（千張/四百張大戶與股東人數）
圖表：matplotlib + mplfinance（Noto Sans CJK 中文字型，TradingView 風格深色主題）
```

| 項目 | 值 |
|------|-----|
| GCP 專案 | `stockv-linebot` |
| Cloud Run 服務 | `stockv`（asia-east1） |
| 服務網址 | `https://stockv-129246509990.asia-east1.run.app` |
| LINE channel | StockV（channel ID 2010793948，LINE ID `@564vgteu`） |

## 本地開發與測試

```bash
# Lint 與單元測試（全域及各核心模組單檔分支覆蓋率皆須 >= 90%）
.venv/bin/ruff check app tests
.venv/bin/pytest --cov --cov-report=term-missing

# 使用 Docker（與正式環境一致）
docker build -t stockv .
docker run --rm -p 8080:8080 --env-file .env stockv

# 圖表煙霧測試（不需 LINE 憑證）
docker run --rm -v "$PWD/tests:/srv/tests" -v "$PWD/test-output:/srv/test-output" \
  stockv python tests/manual_test.py
```

`.env`（不進版控）必填兩個值，皆從 [LINE Developers Console](https://developers.line.biz/console/channel/2010793948/messaging-api) 取得（另可選填 `FINMIND_API_TOKEN` 提升 FinMind 免費額度上限）：

```
LINE_CHANNEL_SECRET=<Basic settings 頁的 Channel secret>
LINE_CHANNEL_ACCESS_TOKEN=<Messaging API 頁的 Channel access token>
```

## 部署與排程（CI/CD）

1. **PR 與合併自動部署（`.github/workflows/ci.yml`）**：
   - **CI 檢查**：Ruff lint + pytest 單元測試（總覆蓋率與各核心模組單檔分支覆蓋率皆須 ≥ 90%）。
   - **智慧無金鑰部署（CD）**：合併至 `main` 且執行期檔案（`app/`、`Dockerfile`、`requirements.txt`）有變更時，透過 GCP Workload Identity Federation（OIDC，無靜態金鑰）自動部署至 Cloud Run（`max-instances=1`）並執行健康檢查驗證；純文件或測試變更會自動跳過重部署。
2. **每週集保籌碼快照同步（`.github/workflows/sync-tdcc.yml`）**：
   - 每週六 `08:30`（台灣時間）自動透過 OIDC 觸發台灣區（`asia-east1`）Cloud Build 執行 `scripts/sync_tdcc.py`，下載集保結算所開放資料 CSV 並計算千張/四百張大戶比例與股東人數週增減，輸出精簡 JSON 至 `gs://stockv-linebot-data/tdcc_latest.json`，讓線上 `T` 指令零延遲讀取。

如需手動觸發或從本機緊急部署：

```bash
gcloud run deploy stockv --source . --region asia-east1 --project stockv-linebot --max-instances=1
```

環境變數已存在服務設定中，重新部署不會遺失。若要更改：

```bash
gcloud run services update stockv --region asia-east1 --project stockv-linebot \
  --set-env-vars "^@^LINE_CHANNEL_SECRET=...@LINE_CHANNEL_ACCESS_TOKEN=...@BASE_URL=https://stockv-129246509990.asia-east1.run.app"
```

## 維運備忘

- **費用與限流防護**：無資料庫無狀態架構，LINE 全程使用免費回覆訊息（`reply`）不消耗月度推播額度；內建原子限流（單一用戶 4 秒冷卻防連點、群組同指令 30 秒冷卻、每日 1,500 次總量保護）與分級快取（報價/走勢 10 秒、K 線 30 秒、盤後籌碼/股利/基本面 10 分鐘），穩定落在 Cloud Run 與 GCS 免費額度內。
- **冷啟動**：閒置縮容至 0 後第一則指令約多等 5–10 秒屬正常現象（私訊會自動顯示 LINE 原生載入動畫）。
- **記錄查詢**：`gcloud run services logs read stockv --region asia-east1 --project stockv-linebot`
- **圖表儲存**：正式環境將 PNG 上傳至 GCS 免費額度區 bucket（`gs://stockv-linebot-charts`，位於 `us-west1`，透過 Lifecycle 規則保留 7 天自動清除），避免 Cloud Run 休眠或重新部署造成聊天室歷史圖表失效；本地開發未設 `GCS_CHART_BUCKET` 時自動退回 `/tmp`（30 分鐘清除）。
