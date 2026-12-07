@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

echo ==============================================================
echo   APPLE BACKUP ASSISTANT (202612.v6) 視窗電腦啟動器
echo ==============================================================
echo.

where python >nul 2>nul
if errorlevel 1 goto NO_PYTHON

python -c "import webview, PIL, win32com, googleapiclient, google_auth_oauthlib" >nul 2>nul
if not errorlevel 1 goto RUN_SYSTEM

if not exist ".venv\Scripts\python.exe" goto CREATE_VENV
goto INSTALL_DEPS

:CREATE_VENV
echo [初次啟動] 正在建立獨立運作環境，請稍候...
python -m venv .venv
if errorlevel 1 goto FAIL_EXIT

:INSTALL_DEPS
echo [初次啟動] 正在安裝精品視窗與雲端連線元件，完成後將自動開啟視窗...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto FAIL_EXIT
echo [啟動中] 正在開啟視窗...
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:RUN_SYSTEM
echo [啟動中] 正在開啟視窗...
start "" pythonw main.py
exit /b 0

:NO_PYTHON
echo [錯誤] 這台電腦尚未安裝 Python 執行環境，請先安裝 Python 3.10 以上版本！
pause
exit /b 1

:FAIL_EXIT
echo [錯誤] 環境初始化失敗，請截圖上方訊息回報給老師協助排查！
pause
exit /b 1
