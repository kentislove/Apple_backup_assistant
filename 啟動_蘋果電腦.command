#!/bin/bash
set -e
export LANG="zh_TW.UTF-8"
export LC_ALL="zh_TW.UTF-8"
export PYTHONUTF8=1
export PYTHONIOENCODING="utf-8"

cd "$(dirname "$0")"

echo "=============================================================="
echo "  APPLE BACKUP ASSISTANT (202612.v6) 蘋果電腦啟動器"
echo "=============================================================="
echo ""

if ! command -v python3 >/dev/null 2>&1; then
    echo "[錯誤] 這台電腦尚未安裝 Python 3，請先安裝 Python 3.10 以上版本。"
    read -n 1 -s -r -p "按任意鍵關閉視窗..."
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "[初次啟動] 正在建立獨立運作環境，請稍候..."
    python3 -m venv .venv
fi

source .venv/bin/activate

if ! python -c "import webview, PIL, pillow_heif, pymobiledevice3, googleapiclient, google_auth_oauthlib" >/dev/null 2>&1; then
    echo "[初次啟動] 正在安裝精品視窗、蘋果直連與谷歌雲端元件，只需執行一次..."
    pip install --upgrade pip
    pip install -r requirements.txt
fi

echo "[啟動中] 正在開啟視窗..."
python main.py
