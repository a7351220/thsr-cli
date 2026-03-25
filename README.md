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

## 技術細節

- **HTTP Client**: `curl_cffi` 模擬 Chrome TLS 指紋，繞過 Akamai CDN 偵測
- **驗證碼模型**: CNN + Bidirectional LSTM + CTC，專門用 ~2000 張高鐵驗證碼訓練，ONNX Runtime 推論（~1 秒）
- **並發搶票**: 多 thread 預熱 session，00:00 同時送出
- **監控 Pipeline**: 等待期間背景預熱下一個 session，查詢間隔零浪費

## License

MIT
