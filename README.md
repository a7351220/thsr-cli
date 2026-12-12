# THSR-CLI

台灣高鐵搶票 CLI 工具。

## 功能

- **訂票** — 自動填表 + 驗證碼辨識，一鍵完成訂票
- **搶開賣票** — 等到 00:00 開賣瞬間，多 session 並發搶票
- **監控退票** — 持續掃描指定時段，偵測到退票立刻搶下
- **驗證碼 OCR** — 使用專為高鐵驗證碼訓練的 CNN+RNN 模型（ONNX），辨識率高
- **個資記憶** — 儲存個人資料，下次不用重打
- **互動選單** — 不用記參數，跟著選單走就好

## 安裝

需要 [uv](https://docs.astral.sh/uv/)。不需要額外安裝任何東西，`uv run` 會自動處理依賴。

```bash
git clone https://github.com/a7351220/thsr-cli.git
cd thsr-cli
```

## 使用方式

### 互動模式（推薦）

```bash
uv run thsr.py
```

跟著選單選出發站、到達站、日期、時間，自動帶入已儲存的個資。

### 儲存個資

```bash
uv run thsr.py config set --id A123456789 --phone 0912345678 --email you@example.com
uv run thsr.py config show
uv run thsr.py config clear
```

個資存在 `~/.thsr-cli.json`，權限 600（僅自己可讀），不會被 git 追蹤。

### 直接訂票

```bash
uv run thsr.py book \
  --from 台北 --to 左營 \
  --date 2027/04/23 --time 08:00 \
  --adult 2
```

### 搶開賣票（00:00 並發模式）

```bash
uv run thsr.py book \
  --from 台北 --to 左營 \
  --date 2027/04/23 --time 08:00 \
  --adult 2 --wait --concurrent 5
```

預設於搭車日前 28 天的台灣時間 00:00 開賣，提前 8 秒準備。特殊開賣日可用 `--target-time "2027/03/26 00:00:00"` 覆寫（自動啟用定時模式）。同一次搶票僅一個工作執行緒能送出最終確認。

### 監控退票

```bash
uv run thsr.py monitor \
  --from 台北 --to 左營 \
  --date 2027/04/23 --time-range 07:00-12:00 \
  --adult 2
```

平時每 30–90 秒查詢一次。台灣時間 00:00 至 00:30 前預設縮短為 10–20 秒，原設定更快時取較短值。超過兩小時的範圍每輪改查下一個時段，例如 06:00–12:00 依序查 06、08、10、12 點，再回到 06 點。下次查詢前才準備新連線，過期即丟棄。驗證碼失敗會退避 2–30 秒。

### 限定班次與票種

`book`（含定時）和 `monitor` 均可同時指定時間、車次及車廂。只會選取符合所有條件的班次，時間含起訖兩端。

```bash
uv run thsr.py book --from 台北 --to 左營 --date 2027/04/23 \
  --time-range 08:00-10:00 --train-no 132,136 --cabin business --adult 1 --child 1
```

車廂預設 `standard`。成人票預設 1 張，其他票種為 `--child`、`--disabled`、`--senior`、`--student`，各預設 0 張。合計須為 1–10 張；不買成人票時請指定 `--adult 0`。

### 訂票紀錄

`uv run thsr.py history` 顯示成功紀錄，`uv run thsr.py history --clear` 只清空本機紀錄，不會取消訂位。紀錄存於 `~/.thsr-cli-history.json`（權限 600），含取票代號、時間、路線、日期和訂票摘要，不含乘客聯絡資料或身分證字號。

### 測試連線

```bash
uv run thsr.py test
```

### 其他選項

| 選項 | 說明 |
|---|---|
| `--seat window/aisle` | 靠窗或走道 |
| `--no-sync-clock` | 定時訂票停用 HTTP Date 校時；校時失敗也使用本機時間 |
| `--min-captcha-confidence` | 預設 0.5，低於門檻最多換 2 張，仍不足則該次不送出。設 0 停用 |
| `--peak-window` | 退票高峰加速時段（預設 `00:00-03:00`，支援跨午夜） |
| `--peak-interval-min`、`--peak-interval-max` | 尖峰監控間隔秒數（預設 10–20 秒）；`--no-peak-boost` 停用 |
| `--no-desktop-notify` | 停用 macOS 訂票成功通知 |
| `-v`、`--verbose` | book、monitor、test 顯示 HTTP 狀態、耗時、辨識信心與連線資訊 |
| `--impersonate` | curl_cffi 設定，依序採用命令列、`THSR_IMPERSONATE`、`chrome` |
| `--manual-captcha` | 手動輸入驗證碼 |
| `--prewarm-seconds N` | 提前準備秒數（預設 8） |
| `--webhook-url URL` | Discord（content）或 Slack／一般 Webhook（text） |
| `--telegram-token TOKEN`、`--telegram-chat-id ID` | Telegram 通知（兩者皆需設定） |
| `--line-token TOKEN` | 保留相容；LINE Notify 已於 2025-03-31 停用 |
| `--concurrent N` | 搶票並發數（預設 3） |
| `--retry N` | 最大重試次數 |
| `--interval-min/max` | 監控掃描間隔秒數 |

個資依序讀取命令列、環境變數（`THSR_ID`、`THSR_PHONE`、`THSR_EMAIL`）、設定檔。通知可用 `THSR_WEBHOOK_URL`、`THSR_TELEGRAM_TOKEN`、`THSR_TELEGRAM_CHAT_ID`；成功通知含取票代號。手動驗證碼需要互動終端。

**若最終確認逾時或沒有明確取票代號，請先查詢訂位紀錄。** 程式會停止重試；監控模式此時正常退出，避免 Compose 自動重啟。通知失敗不影響訂票結果。

### Docker

```bash
# Build
docker build -t thsr-cli .

# 監控退票
docker run --rm --env-file .env thsr-cli monitor \
  --from 台北 --to 左營 --date 2027/04/23 --time-range 07:00-12:00 \
  --adult 2

# docker-compose（先設定 .env）
cp .env.example .env  # 填入個資，並在 docker-compose.yml 更新搭車日期
docker compose up -d monitor
```

## 技術架構

### 系統流程

```
┌──────────────────────────────────────────────────────┐
│                     THSR-CLI                         │
├──────────────────────────────────────────────────────┤
│                                                      │
│  使用者輸入                                           │
│    ├─ CLI 參數 (--from, --to, --date ...)            │
│    ├─ 互動選單 (go 模式)                              │
│    └─ 個資設定檔 (~/.thsr-cli.json)                   │
│                           │                          │
│                           ▼                          │
│  ┌─────────────────────────────────────────┐         │
│  │          HTTP Client (curl_cffi)        │         │
│  │   模擬 Chrome TLS 指紋 (JA3/JA4)    │         │
│  │   繞過 Akamai Bot Manager 偵測          │         │
│  └─────────────┬───────────────────────────┘         │
│                │                                     │
│                ▼                                     │
│  ┌─────────────────────────────────────────┐         │
│  │        高鐵訂票系統 (Apache Wicket)       │         │
│  │   Step 1: GET 首頁 → JSESSIONID         │         │
│  │   Step 2: 下載驗證碼 → OCR 辨識          │         │
│  │   Step 3: POST 查詢表單                  │         │
│  │   Step 4: POST 選擇班次                  │         │
│  │   Step 5: POST 填個資 → 取得取票代號      │         │
│  └─────────────────────────────────────────┘         │
│                                                      │
└──────────────────────────────────────────────────────┘
```

### 驗證碼 OCR 模型

高鐵驗證碼的特徵：
- 4 個字元
- 只使用 23 個字元：`2 3 4 5 6 7 8 9 C D F G H K M N P R T V W Y Z`（排除易混淆的 0, 1, A, B, E, I, O 等）
- 160x50 像素，有噪點和干擾線

**模型架構（CNN + BiLSTM + CTC）：**

```
Input (1, 160, 50, 1)  灰階圖片
    │
    ├─ Conv2D(32, 3x3) + ReLU + MaxPool(2x2)    → 特徵提取
    ├─ Conv2D(64, 3x3) + ReLU + MaxPool(2x2)    → 深層特徵
    ├─ Reshape(40, 768)                          → 展平為序列
    ├─ Dense(64) + ReLU                          → 降維
    ├─ Bidirectional LSTM(128)                   → 序列建模（前後文）
    ├─ Bidirectional LSTM(64)                    → 精煉序列特徵
    └─ Dense(25) + Softmax                       → 23 字元 + blank + padding
            │
            ▼
    CTC Greedy Decode → "H2FK"
```

- **訓練資料**: ~2000 張真實高鐵驗證碼（來自 [THSR-Sniper](https://github.com/SeanChangX/THSR-Sniper)）
- **原始格式**: TensorFlow/Keras `.keras`（需要 TensorFlow ~500MB）
- **轉換**: 手動抽取權重 → 用 ONNX helper 重建圖 → 驗證輸出一致（max diff < 1e-7）
- **推論格式**: ONNX Runtime（~20MB），首次使用時載入並暖機一次

**圖片前處理 pipeline（balanced mode）：**

```
原圖 → Resize(160x50) + 白底 padding
     → MedianFilter(3)           去噪
     → Contrast(1.5)             增強對比
     → Brightness(1.1)           微調亮度
     → UnsharpMask(120%, r=1)    銳利化
     → 灰階 → float32 / 255     正規化
     → Transpose(W, H, C)        轉為模型輸入格式
```

### 離線驗證

在已安裝 requirements.txt 的環境執行，不會連線至高鐵：

```bash
python -m unittest discover -s tests -v
python benchmarks/bench_local.py
```

基準使用四份約 40 KB 合成頁面與 160×50 JPEG，量測解析與暖機後 OCR 耗時，不代表實際訂票速度或辨識率。

### 高鐵訂票系統參數

**站點代碼：**

| 代碼 | 站名 | 代碼 | 站名 |
|------|------|------|------|
| 1 | 南港 | 7 | 台中 |
| 2 | 台北 | 8 | 彰化 |
| 3 | 板橋 | 9 | 雲林 |
| 4 | 桃園 | 10 | 嘉義 |
| 5 | 新竹 | 11 | 台南 |
| 6 | 苗栗 | 12 | 左營 |

**表單端點（Apache Wicket）：**

| 步驟 | URL |
|------|-----|
| 首頁 | `https://irs.thsrc.com.tw/IMINT/?locale=tw` |
| 查詢 | `…/IMINT/;jsessionid={ID}?wicket:interface=:0:BookingS1Form::IFormSubmitListener` |
| 選車次 | `…/IMINT/?wicket:interface=:1:BookingS2Form::IFormSubmitListener` |
| 確認 | `…/IMINT/?wicket:interface=:2:BookingS3Form::IFormSubmitListener` |

**開賣規則：**
- 搭車日前 **28 天** 凌晨 00:00 開賣
- 連假期間可能提前開賣
- 付款期限為訂票後 **3 天內**

### 依賴

| 套件 | 用途 | 大小 |
|------|------|------|
| `curl_cffi` | HTTP client + Chrome TLS 指紋模擬 | ~8MB |
| `beautifulsoup4` | HTML 解析 | ~0.5MB |
| `onnxruntime` | 驗證碼模型推論 | ~16MB |
| `Pillow` | 圖片前處理 | ~7MB |
| `numpy` | 數值運算 | ~16MB |

總依賴約 **~50MB**（對比 TensorFlow 方案的 ~500MB）。

### 專案結構

```
thsr-cli/
├── thsr.py                 # 主程式（所有邏輯在單一檔案）
├── ocr/
│   ├── thsr_captcha.onnx   # ONNX 驗證碼模型 (1.7MB)
│   ├── thsr_weights.npz    # 模型權重備份
│   └── convert_to_onnx.py  # 權重 → ONNX 轉換腳本
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── deploy.sh               # GCP VM 一鍵部署腳本
└── requirements.txt
```

## License

MIT
