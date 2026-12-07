#!/bin/bash
set -e
export LANG="zh_TW.UTF-8"
export LC_ALL="zh_TW.UTF-8"
export PYTHONUTF8=1
export PYTHONIOENCODING="utf-8"

cd "$(dirname "$0")"

echo "================================================================"
echo "  封裝 APPLE BACKUP ASSISTANT (202612.v6) 蘋果獨立應用程式"
echo "================================================================"
echo ""

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi

source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt pyinstaller

pyinstaller --noconfirm --windowed --name "APPLE BACKUP ASSISTANT" --icon "ui/app_icon.png" --collect-all webview --collect-all pillow_heif --collect-all pymobiledevice3 --collect-all googleapiclient --collect-all google_auth_oauthlib --add-data "ui:ui" --add-data "谷歌雲端鑰匙申請圖解教學.md:." --add-data "使用說明書.md:." main.py

echo ""
echo "[完成] 獨立應用程式已輸出至 dist/APPLE BACKUP ASSISTANT.app"
