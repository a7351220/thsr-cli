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
  --date 2026/04/23 --time 08:00 \
  --adult 2
```

### 搶開賣票（00:00 並發模式）

```bash
uv run thsr.py book \
  --from 台北 --to 左營 \
  --date 2026/04/23 --time 08:00 \
  --adult 2 --wait --concurrent 5
```

開賣前自動預熱 5 個 session（各自解好驗證碼），00:00 一到同時送出。

### 監控退票

```bash
uv run thsr.py monitor \
  --from 台北 --to 左營 \
  --date 2026/04/23 --time-range 07:00-12:00 \
  --adult 2
```

每 30-90 秒掃一次，偵測到指定時段有票就自動搶。背景預熱下一個 session，無縫銜接。

### 測試連線

```bash
uv run thsr.py test
```

### 其他選項

| 選項 | 說明 |
|---|---|
| `--seat window/aisle` | 靠窗或走道 |
| `--manual-captcha` | 手動輸入驗證碼 |
| `--line-token TOKEN` | 搶到票推 Line Notify |
| `--concurrent N` | 搶票並發數（預設 3） |
| `--retry N` | 最大重試次數 |
| `--interval-min/max` | 監控掃描間隔秒數 |

### Docker

```bash
# Build
docker build -t thsr-cli .

# 監控退票
docker run --rm thsr-cli monitor \
  --from 台北 --to 左營 --date 2026/04/23 --time-range 07:00-12:00 \
  --adult 2 --id A123456789 --phone 0912345678 --email you@example.com

# docker-compose（先設定 .env）
cp .env.example .env  # 填入個資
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
│  │   模擬 Chrome 120 TLS 指紋 (JA3/JA4)    │         │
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

### 繞過 Akamai CDN 偵測

高鐵訂票系統 (`irs.thsrc.com.tw`) 由 Akamai CDN 保護，會透過 TLS 指紋（JA3/JA4）偵測非瀏覽器流量。

- **原生 `requests`**: TLS handshake 成功，但 HTTP 請求完全無回應（被靜默丟棄）
- **`curl_cffi`**: 使用 curl-impersonate 模擬 Chrome 120 的完整 TLS 指紋，包含 cipher suite 順序、extensions、ALPN 等，CDN 無法區分與真實瀏覽器的差異

```python
from curl_cffi import requests
session = requests.Session(impersonate="chrome120")
```

> 注意：GCP/AWS 等雲端 IP 段會被 Akamai 在 IP 層級封鎖，此時即使 TLS 指紋正確也無法連線。建議在家用網路或非雲端 IP 環境下使用。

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
- **推論格式**: ONNX Runtime（~20MB），啟動 ~1 秒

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

### 並發搶票機制（Rush Mode）

`--wait` 模式的時序：

```
23:59:50  倒數計時中...
          │
23:59:55  開始並發預熱 N 個 session
          ├─ Thread #1: GET 首頁 → 取 JSESSIONID → 下載驗證碼 → OCR
          ├─ Thread #2: GET 首頁 → 取 JSESSIONID → 下載驗證碼 → OCR
          └─ Thread #3: GET 首頁 → 取 JSESSIONID → 下載驗證碼 → OCR
          所有 session 就緒（驗證碼已解好、表單已填好）
          │
00:00:00  同時送出所有 session 的訂票表單
          ├─ #1 POST → 驗證碼錯 ✗
          ├─ #2 POST → 成功 ✓ → 選班次 → 填個資 → 取票代號
          └─ #3 POST → 驗證碼錯 ✗
          任一成功即停止
          │
          若全部失敗 → 重新預熱 N 個 → 再送（最多 retry 輪）
```

**單輪成功率估算**：假設 OCR 準確率 ~70%，3 並發的情況下至少一個正確的機率為 `1 - 0.3^3 = 97.3%`。

### 監控退票 Pipeline

一般做法是查完一輪等待後再建新 session，浪費了等待期間的時間。本工具在等待期間就開始背景預熱下一個 session：

```
正常做法：
  查詢 ──→ 等 60s ──→ 建 session + OCR (5s) ──→ 查詢 ──→ ...
                                  ▲ 浪費 5 秒

Pipeline 做法：
  查詢 ──→ 等 60s（同時背景預熱）──→ 直接送出 ──→ 等 60s ...
                  └─ Thread: 建 session + OCR    ▲ 零浪費
```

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
