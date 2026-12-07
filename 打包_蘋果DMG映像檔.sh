#!/bin/bash
set -e
export LANG="zh_TW.UTF-8"
export LC_ALL="zh_TW.UTF-8"
export PYTHONUTF8=1
export PYTHONIOENCODING="utf-8"

cd "$(dirname "$0")"

ARCH="$(uname -m)"
if [ "$ARCH" = "arm64" ]; then
    ARCH_TAG="AppleSilicon"
else
    ARCH_TAG="Intel"
fi

echo "=================================================================="
echo "  封裝 APPLE BACKUP ASSISTANT (202612.v6) 蘋果安裝映像檔 ($ARCH_TAG)"
echo "=================================================================="
echo ""

if [ "$(uname -s)" != "Darwin" ]; then
    echo "[提示] 此腳本需於蘋果電腦系統執行。"
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "[步驟 1/4] 正在建立獨立運作環境..."
    python3 -m venv .venv
fi

source .venv/bin/activate
echo "[步驟 2/4] 正在安裝必要元件與封裝工具..."
pip install --upgrade pip
pip install -r requirements.txt pyinstaller

echo "[步驟 3/4] 正在將高解析圖示轉換為蘋果專用多尺寸圖示組..."
ICONSET_DIR="build/app_icon.iconset"
rm -rf "$ICONSET_DIR"
mkdir -p "$ICONSET_DIR"
sips -z 16 16     ui/app_icon.png --out "$ICONSET_DIR/icon_16x16.png" >/dev/null
sips -z 32 32     ui/app_icon.png --out "$ICONSET_DIR/icon_16x16@2x.png" >/dev/null
sips -z 32 32     ui/app_icon.png --out "$ICONSET_DIR/icon_32x32.png" >/dev/null
sips -z 64 64     ui/app_icon.png --out "$ICONSET_DIR/icon_32x32@2x.png" >/dev/null
sips -z 128 128   ui/app_icon.png --out "$ICONSET_DIR/icon_128x128.png" >/dev/null
sips -z 256 256   ui/app_icon.png --out "$ICONSET_DIR/icon_128x128@2x.png" >/dev/null
sips -z 256 256   ui/app_icon.png --out "$ICONSET_DIR/icon_256x256.png" >/dev/null
sips -z 512 512   ui/app_icon.png --out "$ICONSET_DIR/icon_256x256@2x.png" >/dev/null
sips -z 512 512   ui/app_icon.png --out "$ICONSET_DIR/icon_512x512.png" >/dev/null
sips -z 1024 1024 ui/app_icon.png --out "$ICONSET_DIR/icon_512x512@2x.png" >/dev/null
iconutil -c icns "$ICONSET_DIR" -o ui/app_icon.icns

echo "[步驟 4/4] 正在封裝蘋果應用程式並壓製安裝映像檔..."
pyinstaller --noconfirm --windowed --name "APPLE BACKUP ASSISTANT" --icon "ui/app_icon.icns" --osx-bundle-identifier "com.applebackupassistant.v202612" --collect-all webview --collect-all pillow_heif --collect-all pymobiledevice3 --collect-all googleapiclient --collect-all google_auth_oauthlib --collect-all certifi --hidden-import webview.platforms.cocoa --hidden-import httplib2 --hidden-import google_auth_httplib2 --add-data "ui:ui" --add-data "谷歌雲端鑰匙申請圖解教學.md:." --add-data "使用說明書.md:." main.py

DMG_STAGE="build/dmg_staging"
rm -rf "$DMG_STAGE"
mkdir -p "$DMG_STAGE"
cp -R "dist/APPLE BACKUP ASSISTANT.app" "$DMG_STAGE/"
cp "使用說明書.md" "$DMG_STAGE/"
cp "谷歌雲端鑰匙申請圖解教學.md" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"

DMG_OUT="dist/APPLE_BACKUP_ASSISTANT_202612.v6_Mac_${ARCH_TAG}.dmg"
rm -f "$DMG_OUT"
for attempt in 1 2 3; do
    echo "正在壓製安裝映像檔（第 $attempt 次嘗試）..."
    if hdiutil create -volname "APPLE BACKUP ASSISTANT" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG_OUT"; then
        break
    fi
    sleep 3
done
test -f "$DMG_OUT"

echo ""
echo "[完成] 蘋果電腦安裝映像檔已產出：$DMG_OUT"
