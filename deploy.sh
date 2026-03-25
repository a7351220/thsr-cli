#!/bin/bash
# =============================================================================
# THSR-CLI GCP 一鍵部署腳本
#
# 使用方式：
#   1. 建立 GCP e2-micro VM（asia-east1，免費方案）
#   2. SSH 進去
#   3. 把這個腳本丟上去跑：
#      curl -fsSL https://raw.githubusercontent.com/a7351220/thsr-cli/main/deploy.sh | bash
#   4. 依照提示填入個資和搶票條件
# =============================================================================

set -e

echo "=================================="
echo "  THSR-CLI 部署腳本"
echo "=================================="

# --- 安裝 uv ---
if ! command -v uv &> /dev/null; then
    echo "[1/4] 安裝 uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
    # 寫入 profile 讓下次登入也有
    echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
else
    echo "[1/4] uv 已安裝"
fi

# --- Clone repo ---
INSTALL_DIR="$HOME/thsr-cli"
if [ -d "$INSTALL_DIR" ]; then
    echo "[2/4] 更新程式碼..."
    cd "$INSTALL_DIR" && git pull
else
    echo "[2/4] 下載程式碼..."
    git clone https://github.com/a7351220/thsr-cli.git "$INSTALL_DIR"
    cd "$INSTALL_DIR"
fi

# --- 預裝依賴 ---
echo "[3/4] 安裝依賴..."
uv run thsr.py stations > /dev/null 2>&1
echo "  依賴安裝完成"

# --- 設定個資 ---
echo "[4/4] 設定個人資料"

if [ -f "$HOME/.thsr-cli.json" ]; then
    echo "  已有儲存的個資："
    uv run thsr.py config show
    read -p "  重新設定？[y/N]: " reset
    if [ "$reset" = "y" ] || [ "$reset" = "Y" ]; then
        read -p "  身分證字號: " THSR_ID
        read -p "  手機號碼: " THSR_PHONE
        read -p "  Email: " THSR_EMAIL
        uv run thsr.py config set --id "$THSR_ID" --phone "$THSR_PHONE" --email "$THSR_EMAIL"
    fi
else
    read -p "  身分證字號: " THSR_ID
    read -p "  手機號碼: " THSR_PHONE
    read -p "  Email: " THSR_EMAIL
    uv run thsr.py config set --id "$THSR_ID" --phone "$THSR_PHONE" --email "$THSR_EMAIL"
fi

# --- 測試連線 ---
echo ""
echo "測試高鐵連線..."
uv run thsr.py test

echo ""
echo "=================================="
echo "  部署完成！"
echo "=================================="
echo ""
echo "使用方式："
echo ""
echo "  # 互動模式"
echo "  cd ~/thsr-cli && uv run thsr.py"
echo ""
echo "  # 背景監控（關 SSH 也不會斷）"
echo "  cd ~/thsr-cli && nohup uv run thsr.py monitor \\"
echo "    --from 台北 --to 左營 \\"
echo "    --date 2026/04/03 --time-range 06:00-12:00 \\"
echo "    --adult 2 > thsr.log 2>&1 &"
echo ""
echo "  # 看 log"
echo "  tail -f ~/thsr-cli/thsr.log"
echo ""
echo "  # 停止監控"
echo "  pkill -f 'thsr.py monitor'"
echo ""
