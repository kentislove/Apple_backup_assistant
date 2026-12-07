@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

echo ================================================================
echo   封裝 APPLE BACKUP ASSISTANT (202612.v6) 視窗獨立執行檔
echo ================================================================
echo.

where python >nul 2>nul
if errorlevel 1 goto NO_PYTHON

python -c "import PyInstaller" >nul 2>nul
if not errorlevel 1 goto DO_BUILD
echo [準備中] 尚未安裝封裝工具，正在自動安裝...
python -m pip install pyinstaller
if errorlevel 1 goto FAIL_EXIT

:DO_BUILD
echo [封裝中] 正在建立獨立發行資料夾（完成後位於 dist 資料夾內）...
python -m PyInstaller --noconfirm --windowed --name "APPLE BACKUP ASSISTANT" --icon "ui\app_icon.ico" --collect-all webview --collect-all pillow_heif --collect-all googleapiclient --collect-all google_auth_oauthlib --hidden-import win32com.client --hidden-import pythoncom --add-data "ui;ui" --add-data "谷歌雲端鑰匙申請圖解教學.md;." --add-data "使用說明書.md;." main.py
if errorlevel 1 goto FAIL_EXIT

echo.
echo [完成] 獨立執行檔已輸出至 dist\APPLE BACKUP ASSISTANT\
echo 請將該資料夾壓縮後分享給視窗電腦使用者即可直接雙擊使用！
pause
exit /b 0

:NO_PYTHON
echo [錯誤] 找不到 Python 執行環境，無法進行封裝！
pause
exit /b 1

:FAIL_EXIT
echo [錯誤] 封裝過程中發生錯誤，請查看上方提示訊息！
pause
exit /b 1
