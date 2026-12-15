# -*- coding: utf-8 -*-
"""
蘋果手機照片與影片自動備份工具 — 第五版（蘋果極簡純白精品獨立視窗版）

採用跨平台獨立桌面視窗引擎（視窗電腦與蘋果電腦皆原生獨立視窗、無網址列），
結合蘋果極簡純白雙欄介面與既有穩定核心模組：
1. 蘋果手機跨系統雙引擎（蘋果直連高速通道＋視窗免驅動內建通道）
2. 四合一備份目的地（本機電腦、外接硬碟、谷歌雲端直傳、谷歌虛擬磁碟）
3. 雙層「年／月」精準歸檔、兩階段防重、全程唯讀絕不刪檔、中文明細報表
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import webview

from backup_ledger import BackupSessionSummary
from config_manager import ConfigManager, get_app_base_dir
from device_detector import DetectedDevice, DeviceManager, create_local_folder_device
from external_drive_service import (
    ExternalDriveInfo,
    detect_external_drives,
    validate_external_target_path,
)
from google_drive_service import (
    GoogleAccountInfo,
    GoogleDriveDirectClient,
    detect_google_drive_desktop_mounts,
    is_google_drive_library_available,
)
from media_organizer import BackupOrganizer, GoogleDriveDirectOrganizer


APP_TITLE = "APPLE BACKUP ASSISTANT"
APP_VERSION = "202612.v8.2"


def get_ui_asset_path(filename: str) -> Path:
    """取得內嵌介面資源檔位置（相容開發執行與獨立封裝後環境）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "ui" / filename
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / "ui" / filename


def get_ui_index_path() -> Path:
    return get_ui_asset_path("index.html")


def _apply_windows_app_id() -> None:
    """在視窗電腦建立視窗前設定專屬應用程式識別碼，讓工作列獨立顯示本程式專屬圖示。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AppleBackupAssistant.202612.v8.2")  # type: ignore[attr-defined]
    except Exception:
        pass


def _apply_windows_window_icon(title: str, ico_path: Path) -> None:
    """於視窗電腦將專屬圖示精準套用到視窗左上角標題列與下方工作列。"""
    if sys.platform != "win32" or not ico_path.exists():
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        hicon_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        hicon_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        if not hicon_small and not hicon_big:
            return

        # 視窗剛顯示時稍微重試數次確保取得正確視窗控制碼
        for _ in range(25):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                if hicon_small:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
                if hicon_big:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                break
            time.sleep(0.1)
    except Exception:
        pass


def get_resource_file_path(filename: str) -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / filename
        if cand.exists():
            return cand
    return get_app_base_dir() / filename


def open_path_in_os(target_path: str | Path) -> Optional[str]:
    """跨系統打開資料夾或檔案，失敗時回傳錯誤說明。"""
    path_str = str(Path(target_path).resolve())
    if not os.path.exists(path_str):
        return f"找不到指定位置：{path_str}"
    try:
        if sys.platform == "win32":
            os.startfile(path_str)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path_str])
        else:
            subprocess.Popen(["xdg-open", path_str])
        return None
    except Exception as exc:
        return f"無法開啟位置：{exc}"


def _safe_dialog_dir(path_str: str) -> str:
    if path_str:
        p = Path(path_str)
        if p.exists() and p.is_dir():
            return str(p)
        if p.parent.exists() and p.parent.is_dir():
            return str(p.parent)
    return str(Path.home())


class DesktopBridgeApi:
    """
    獨立視窗前端與後端核心模組的執行緒安全橋接控制器。
    注意：所有內部狀態屬性均以底線開頭，確保視窗橋接層僅暴露操作方法。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window: Any = None
        self._config = ConfigManager()

        self._stop_polling = threading.Event()
        self._cancel_backup = threading.Event()
        self._is_backing_up = False

        # 手機感應狀態
        self._current_device: Optional[DetectedDevice] = None
        self._auto_backed_up_ids: set[str] = set()
        self._phone_state = "waiting"  # "waiting" | "locked" | "connected"
        self._phone_title = "等待連接蘋果手機"
        self._phone_channel = "雙引擎自動感應待命中"
        self._phone_hint = "請插上傳輸線、解鎖手機螢幕，並於首次連線時點選「信任這台電腦」。"

        # 外接硬碟狀態
        self._external_drives: List[ExternalDriveInfo] = []
        self._last_ext_sig: tuple = ()
        self._ext_status_ok = False
        self._ext_status_text = "正在偵測外接硬碟或隨身碟…"

        # 谷歌雲端直傳狀態
        self._gdrive_client = GoogleDriveDirectClient(
            credentials_path=self._config.get("gdrive_credentials_path"),
            token_path=self._config.get("gdrive_token_path"),
        )
        self._gdrive_account: Optional[GoogleAccountInfo] = None
        self._gdrive_auth_busy = False

        # 谷歌官方虛擬磁碟狀態
        self._gdrive_desktop_detected = False
        self._gdrive_desktop_status = "正在偵測谷歌雲端官方電腦版…"

        # 進度、數據與紀錄
        self._progress_pct = 0
        self._progress_label = "待機就緒，插上蘋果手機即可開始安全備份"
        self._stats = {"scanned": 0, "photos": 0, "videos": 0, "skipped": 0, "failed": 0}
        self._logs: List[Dict[str, Any]] = []
        self._toasts: List[Dict[str, Any]] = []
        self._pending_modal: Optional[Dict[str, Any]] = None

        self._last_report_path: Optional[str] = None
        self._last_cloud_root_url: Optional[str] = None
        self._last_cloud_report_url: Optional[str] = None

        self._add_log(f"歡迎使用 {APP_TITLE}（{APP_VERSION}）！")
        self._add_log("左側可隨時切換四大目的地：本機電腦、外接硬碟、谷歌雲端直傳、谷歌虛擬磁碟。")

        self._refresh_external_drives_internal(silent=True)
        self._refresh_gdrive_desktop_internal(silent=True)
        self._start_silent_google_login()

    def attach_window(self, window: Any) -> None:
        self._window = window

    def start_background_services(self) -> None:
        threading.Thread(target=self._poll_loop, daemon=True).start()

    def shutdown(self) -> None:
        self._cancel_backup.set()
        self._stop_polling.set()

    # ------------------------------------------------------------------
    # 內部狀態與通知工具
    # ------------------------------------------------------------------

    def _add_log(self, msg: str, warn: bool = False) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append({"time": ts, "msg": msg, "warn": warn})
            if len(self._logs) > 800:
                self._logs = self._logs[-600:]

    def _push_toast(self, msg: str, is_error: bool = False) -> None:
        with self._lock:
            self._toasts.append({"msg": msg, "is_error": is_error})

    def _set_modal(self, data: Dict[str, Any]) -> None:
        with self._lock:
            self._pending_modal = data

    def _build_gdrive_status_text(self) -> str:
        if not is_google_drive_library_available():
            return "尚未安裝谷歌雲端連線元件，請先執行啟動腳本安裝套件"
        if self._gdrive_account is not None:
            return f"已登入：{self._gdrive_account.email}（{self._gdrive_account.format_quota_text()}）"
        if self._gdrive_client.has_credentials_file():
            return "已載入鑰匙檔，請點選「登入谷歌帳號」開啟網頁完成授權"
        return "尚未匯入鑰匙檔（可點「鑰匙申請教學」，或改用左側外接硬碟／虛擬磁碟）"

    def _snapshot(self, log_cursor: int = 0) -> Dict[str, Any]:
        with self._lock:
            total_logs = len(self._logs)
            if log_cursor < 0 or log_cursor > total_logs:
                new_logs = list(self._logs)
            else:
                new_logs = self._logs[log_cursor:]
            toasts = list(self._toasts)
            self._toasts.clear()
            modal = self._pending_modal
            self._pending_modal = None

            saved_ext_path = str(self._config.get("external_drive_path", ""))
            ext_items = [
                {
                    "drive_id": d.drive_id,
                    "label": d.format_dropdown_label(),
                    "selected": bool(saved_ext_path and saved_ext_path.lower().startswith(d.root_path.lower())),
                }
                for d in self._external_drives
            ]

            return {
                "os_label": DeviceManager.get_os_summary(),
                "destination_mode": str(self._config.get("destination_mode", "local")),
                "auto_start": bool(self._config.get("auto_start_on_connect", True)),
                "backup_root": str(self._config.get("backup_root", "")),
                "external_drive_path": saved_ext_path,
                "external_drives": ext_items,
                "external_status_ok": self._ext_status_ok,
                "external_status_text": self._ext_status_text,
                "gdrive_root_folder_name": str(self._config.get("gdrive_root_folder_name", "蘋果手機照片備份")),
                "gdrive_logged_in": self._gdrive_account is not None,
                "gdrive_has_creds": self._gdrive_client.has_credentials_file(),
                "gdrive_auth_busy": self._gdrive_auth_busy,
                "gdrive_status_text": self._build_gdrive_status_text(),
                "gdrive_desktop_path": str(self._config.get("gdrive_desktop_path", "")),
                "gdrive_desktop_detected": self._gdrive_desktop_detected,
                "gdrive_desktop_status": self._gdrive_desktop_status,
                "phone_state": self._phone_state,
                "phone_title": self._phone_title,
                "phone_channel": self._phone_channel,
                "phone_hint": self._phone_hint,
                "is_backing_up": self._is_backing_up,
                "progress_pct": self._progress_pct,
                "progress_label": self._progress_label,
                "stats": dict(self._stats),
                "has_report": bool(self._last_cloud_report_url or (self._last_report_path and os.path.exists(self._last_report_path))),
                "new_logs": new_logs,
                "log_cursor": total_logs,
                "toasts": toasts,
                "modal": modal,
            }

    # ------------------------------------------------------------------
    # 前端呼叫的公開橋接方法
    # ------------------------------------------------------------------

    def poll_state(self, log_cursor: int = 0) -> Dict[str, Any]:
        return self._snapshot(int(log_cursor or 0))

    def set_destination_mode(self, mode_key: str) -> Dict[str, Any]:
        if self._is_backing_up:
            return {"error": "目前正在備份中，請等待結束或先按「安全停止」再切換目的地。"}
        if mode_key not in ("local", "external_drive", "gdrive_api", "gdrive_desktop"):
            return {"error": "未知的備份目的地模式"}
        self._config.set("destination_mode", mode_key)
        if mode_key == "external_drive":
            self._refresh_external_drives_internal(silent=True)
        elif mode_key == "gdrive_desktop":
            self._refresh_gdrive_desktop_internal(silent=True)
        return self._snapshot(len(self._logs))

    def set_auto_start(self, enabled: bool) -> Dict[str, Any]:
        self._config.set("auto_start_on_connect", bool(enabled))
        return {"ok": True}

    def clear_logs(self) -> Dict[str, Any]:
        with self._lock:
            self._logs.clear()
        return {"ok": True}

    def _pick_folder_dialog(self, initial_dir: str) -> Optional[str]:
        if self._window is None:
            return None
        dialog_type = getattr(webview, "FileDialog", None)
        folder_const = dialog_type.FOLDER if dialog_type else getattr(webview, "FOLDER_DIALOG", 20)
        result = self._window.create_file_dialog(folder_const, directory=_safe_dialog_dir(initial_dir))
        if result and len(result) > 0:
            return str(result[0])
        return None

    def choose_local_folder(self) -> Dict[str, Any]:
        if self._is_backing_up:
            self._push_toast("備份進行中，請先停止後再更換位置。", True)
            return self._snapshot(len(self._logs))
        chosen = self._pick_folder_dialog(str(self._config.get("backup_root", "")))
        if chosen:
            self._config.set("backup_root", chosen)
            self._add_log(f"已更新本機備份存放位置：{chosen}")
            self._push_toast("已更新本機備份資料夾")
        return self._snapshot(len(self._logs))

    def refresh_external_drives(self) -> Dict[str, Any]:
        self._refresh_external_drives_internal(silent=False)
        return self._snapshot(len(self._logs))

    def select_external_drive(self, drive_id: str) -> Dict[str, Any]:
        for d in self._external_drives:
            if d.drive_id == drive_id:
                folder_name = str(self._config.get("external_folder_name", "蘋果手機照片備份"))
                suggested = d.suggested_backup_path(folder_name)
                self._config.set("external_drive_path", suggested)
                with self._lock:
                    self._ext_status_ok = True
                    self._ext_status_text = f"已選定 {d.volume_label or d.drive_id}｜{d.format_capacity_summary()}"
                self._add_log(f"已切換外接硬碟備份位置：{suggested}")
                self._push_toast("已切換外接硬碟目的地")
                break
        return self._snapshot(len(self._logs))

    def choose_external_folder(self) -> Dict[str, Any]:
        if self._is_backing_up:
            self._push_toast("備份進行中，請先停止後再更換外接位置。", True)
            return self._snapshot(len(self._logs))
        initial = str(self._config.get("external_drive_path", "")) or (
            self._external_drives[0].root_path if self._external_drives else ""
        )
        chosen = self._pick_folder_dialog(initial)
        if chosen:
            self._config.set("external_drive_path", chosen)
            ok, msg = validate_external_target_path(chosen)
            with self._lock:
                self._ext_status_ok = ok
                self._ext_status_text = msg
            self._add_log(f"已手動指定外接硬碟位置：{chosen}")
            self._push_toast("已更新外接硬碟存檔夾", not ok)
        return self._snapshot(len(self._logs))

    def set_gdrive_folder_name(self, name: str) -> Dict[str, Any]:
        clean = (name or "").strip() or "蘋果手機照片備份"
        self._config.set("gdrive_root_folder_name", clean)
        return {"ok": True}

    def import_gdrive_credentials(self) -> Dict[str, Any]:
        if self._window is None:
            return self._snapshot(len(self._logs))
        dialog_type = getattr(webview, "FileDialog", None)
        open_const = dialog_type.OPEN if dialog_type else getattr(webview, "OPEN_DIALOG", 10)
        res = self._window.create_file_dialog(
            open_const,
            directory=str(Path.home() / "Downloads"),
            allow_multiple=False,
            file_types=("谷歌鑰匙檔 (*.json)", "所有檔案 (*.*)"),
        )
        if not res or len(res) == 0:
            return self._snapshot(len(self._logs))

        src = Path(res[0])
        dest = get_app_base_dir() / "google_credentials.json"
        try:
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            self._config.set("gdrive_credentials_path", str(dest))
            self._gdrive_client.credentials_path = dest
            self._add_log("已成功匯入谷歌雲端鑰匙檔，請點選「登入谷歌帳號」完成授權。")
            self._push_toast("鑰匙檔匯入成功！請接著點「登入谷歌帳號」")
        except Exception as exc:
            self._push_toast(f"匯入鑰匙檔失敗：{exc}", True)
        return self._snapshot(len(self._logs))

    def login_or_logout_google(self) -> Dict[str, Any]:
        if self._is_backing_up:
            self._push_toast("備份進行中，無法變更谷歌帳號登入狀態。", True)
            return self._snapshot(len(self._logs))

        if self._gdrive_account is not None:
            self._gdrive_client.logout()
            with self._lock:
                self._gdrive_account = None
            self._add_log("已登出谷歌雲端硬碟帳號。")
            self._push_toast("已登出谷歌帳號")
            return self._snapshot(len(self._logs))

        if not self._gdrive_client.has_credentials_file():
            self._set_modal(
                {
                    "title": "尚未匯入谷歌鑰匙檔",
                    "desc": "使用「谷歌雲端直傳」前需先匯入一次免費鑰匙檔。\n您可以點畫面上的「鑰匙申請教學」五分鐘取得，\n或直接改用左側「外接硬碟」／「谷歌虛擬磁碟」模式！",
                    "is_error": True,
                }
            )
            return self._snapshot(len(self._logs))

        with self._lock:
            self._gdrive_auth_busy = True
        self._add_log("已開啟瀏覽器進行谷歌帳號授權，請在網頁上點選允許…")

        def worker() -> None:
            try:
                acc = self._gdrive_client.login_interactive()
                with self._lock:
                    self._gdrive_account = acc
                    self._gdrive_auth_busy = False
                self._add_log(f"谷歌帳號授權成功：{acc.email}")
                self._push_toast(f"已成功登入 {acc.email}")
            except Exception as exc:
                with self._lock:
                    self._gdrive_auth_busy = False
                self._add_log(f"谷歌帳號授權未完成：{exc}", warn=True)
                self._set_modal({"title": "谷歌登入未完成", "desc": str(exc), "is_error": True})

        threading.Thread(target=worker, daemon=True).start()
        return self._snapshot(len(self._logs))

    def refresh_gdrive_desktop(self) -> Dict[str, Any]:
        self._refresh_gdrive_desktop_internal(silent=False)
        return self._snapshot(len(self._logs))

    def choose_gdrive_desktop_folder(self) -> Dict[str, Any]:
        chosen = self._pick_folder_dialog(str(self._config.get("gdrive_desktop_path", "")))
        if chosen:
            self._config.set("gdrive_desktop_path", chosen)
            with self._lock:
                self._gdrive_desktop_detected = True
                self._gdrive_desktop_status = f"已手動指定雲端虛擬位置：{chosen}"
            self._add_log(f"已手動設定谷歌官方虛擬磁碟位置：{chosen}")
            self._push_toast("已更新谷歌虛擬磁碟位置")
        return self._snapshot(len(self._logs))

    def open_target(self, kind: str) -> Dict[str, Any]:
        if kind == "local":
            p = Path(str(self._config.get("backup_root", "")))
            p.mkdir(parents=True, exist_ok=True)
            err = open_path_in_os(p)
            return {"error": err} if err else {"ok": True}
        if kind == "external":
            raw = str(self._config.get("external_drive_path", "")).strip()
            ok, msg = validate_external_target_path(raw)
            if not ok:
                return {"error": msg}
            err = open_path_in_os(raw)
            return {"error": err} if err else {"ok": True}
        if kind == "gdrive_desktop":
            raw = str(self._config.get("gdrive_desktop_path", "")).strip()
            if not raw:
                return {"error": "尚未設定谷歌虛擬磁碟位置"}
            Path(raw).mkdir(parents=True, exist_ok=True)
            err = open_path_in_os(raw)
            return {"error": err} if err else {"ok": True}
        if kind == "gdrive_web":
            webbrowser.open(self._last_cloud_root_url or "https://drive.google.com/drive/my-drive")
            return {"ok": True}
        if kind == "latest_report":
            if self._last_cloud_report_url:
                webbrowser.open(self._last_cloud_report_url)
                return {"ok": True}
            if self._last_report_path and os.path.exists(self._last_report_path):
                err = open_path_in_os(self._last_report_path)
                return {"error": err} if err else {"ok": True}
            return {"error": "目前還沒有產出備份明細報表"}
        if kind == "credentials_guide":
            guide = get_resource_file_path("谷歌雲端鑰匙申請圖解教學.md")
            err = open_path_in_os(guide)
            return {"error": err} if err else {"ok": True}
        return {"error": "不支援的開啟類型"}

    def start_iphone_backup(self) -> Dict[str, Any]:
        if self._is_backing_up:
            return {"error": "備份正在進行中"}
        if self._current_device is None:
            return {
                "error": "尚未偵測到蘋果手機。\n請確認傳輸線已接穩、手機螢幕已解鎖，並已點選「信任這台電腦」。"
            }
        if self._current_device.is_locked_or_untrusted:
            return {"error": self._current_device.status_hint}
        ok, err = self._validate_destination()
        if not ok:
            return {"error": err}
        self._launch_backup(self._current_device)
        return {"ok": True}

    def start_local_folder_backup(self) -> Dict[str, Any]:
        if self._is_backing_up:
            return {"error": "備份正在進行中"}
        ok, err = self._validate_destination()
        if not ok:
            return {"error": err}
        chosen = self._pick_folder_dialog(str(self._config.get("last_local_source", "")))
        if not chosen:
            return {"ok": True}
        src_path = Path(chosen).resolve()

        mode = str(self._config.get("destination_mode", "local"))
        target_str = ""
        if mode == "local":
            target_str = str(self._config.get("backup_root", ""))
        elif mode == "external_drive":
            target_str = str(self._config.get("external_drive_path", ""))
        elif mode == "gdrive_desktop":
            target_str = str(self._config.get("gdrive_desktop_path", ""))

        if target_str:
            target_path = Path(target_str).resolve()
            if src_path == target_path or target_path in src_path.parents or src_path in target_path.parents:
                return {"error": "來源資料夾與備份存放位置不能重疊或互相包含，請選擇不同的資料夾！"}

        self._config.set("last_local_source", str(src_path))
        self._launch_backup(create_local_folder_device(src_path))
        return {"ok": True}

    def cancel_backup(self) -> Dict[str, Any]:
        if self._is_backing_up:
            self._cancel_backup.set()
            self._add_log("已收到停止指令，等待目前檔案安全寫完後即停止…", warn=True)
            self._push_toast("正在安全停止備份…")
        return {"ok": True}

    # ------------------------------------------------------------------
    # 內部偵測與背景備份流程
    # ------------------------------------------------------------------

    def _start_silent_google_login(self) -> None:
        def worker() -> None:
            acc = self._gdrive_client.try_silent_connect()
            with self._lock:
                self._gdrive_account = acc

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_external_drives_internal(self, silent: bool = True) -> None:
        drives = detect_external_drives()
        sig = tuple((d.drive_id, d.volume_label) for d in drives)
        saved_path = str(self._config.get("external_drive_path", "")).strip()

        with self._lock:
            self._external_drives = drives
            self._last_ext_sig = sig
            if drives:
                chosen = drives[0]
                for d in drives:
                    if saved_path and saved_path.lower().startswith(d.root_path.lower()):
                        chosen = d
                        break
                if not saved_path or not any(saved_path.lower().startswith(d.root_path.lower()) for d in drives):
                    folder_name = str(self._config.get("external_folder_name", "蘋果手機照片備份"))
                    new_path = chosen.suggested_backup_path(folder_name)
                    self._config.set("external_drive_path", new_path)
                self._ext_status_ok = True
                self._ext_status_text = f"已偵測到 {len(drives)} 顆外接磁碟｜{chosen.format_capacity_summary()}"
            else:
                self._ext_status_ok = False
                self._ext_status_text = "未偵測到外接硬碟或隨身碟（請插上外接硬碟，或點下方手動選擇）"

        if not silent:
            if drives:
                self._push_toast(f"已偵測到 {len(drives)} 顆外接硬碟")
                self._add_log(f"重新偵測完成，找到 {len(drives)} 顆外接磁碟。")
            else:
                self._push_toast("目前尚未偵測到外接硬碟或隨身碟", True)

    def _refresh_gdrive_desktop_internal(self, silent: bool = True) -> None:
        mounts = detect_google_drive_desktop_mounts()
        with self._lock:
            if mounts:
                best = mounts[0]
                self._gdrive_desktop_detected = True
                self._gdrive_desktop_status = f"已自動偵測到：{best.label}"
                if not str(self._config.get("gdrive_desktop_path", "")).strip() or not silent:
                    self._config.set("gdrive_desktop_path", best.suggested_backup_path)
            else:
                self._gdrive_desktop_detected = False
                self._gdrive_desktop_status = "未偵測到谷歌雲端官方電腦版（請開啟串流模式或手動選擇資料夾）"
        if not silent:
            if mounts:
                self._push_toast("已自動找到谷歌雲端官方虛擬磁碟")
            else:
                self._push_toast("未偵測到谷歌雲端官方電腦版", True)

    def _validate_destination(self) -> tuple[bool, str]:
        mode = str(self._config.get("destination_mode", "local"))
        if mode == "local":
            if not str(self._config.get("backup_root", "")).strip():
                return False, "請先選擇本機備份資料夾！"
            return True, ""
        if mode == "external_drive":
            return validate_external_target_path(str(self._config.get("external_drive_path", "")))
        if mode == "gdrive_desktop":
            if not str(self._config.get("gdrive_desktop_path", "")).strip():
                return False, "尚未設定谷歌虛擬磁碟位置，請按「重新偵測」或「手動選擇」。"
            return True, ""
        if mode == "gdrive_api":
            if self._gdrive_account is None:
                return False, "您目前選擇「谷歌雲端直傳」模式，請先點選「登入谷歌帳號」完成授權！"
            return True, ""
        return False, "未知的備份目的地模式"

    def _poll_loop(self) -> None:
        prefer_direct = bool(self._config.get("prefer_apple_direct", True))
        while not self._stop_polling.is_set():
            if not self._is_backing_up:
                try:
                    devices, channel_note = DeviceManager.scan_iphones(prefer_apple_direct=prefer_direct)
                    self._handle_phone_scan(devices, channel_note)
                except Exception as exc:
                    self._add_log(f"偵測手機時發生小狀況：{exc}", warn=True)

                try:
                    ext = detect_external_drives()
                    sig = tuple((d.drive_id, d.volume_label) for d in ext)
                    if sig != self._last_ext_sig:
                        self._refresh_external_drives_internal(silent=True)
                        if ext:
                            self._add_log(f"已自動感應到外接硬碟插入（共 {len(ext)} 顆可用）。")
                            self._push_toast("已偵測到外接硬碟插入")
                        else:
                            self._add_log("外接硬碟已拔除。")
                except Exception:
                    pass

            for _ in range(25):
                if self._stop_polling.is_set():
                    break
                time.sleep(0.1)

    def _handle_phone_scan(self, devices: List[DetectedDevice], channel_note: str) -> None:
        if not devices:
            if self._current_device is not None:
                self._add_log(f"已偵測到手機拔除：{self._current_device.device_name}")
                self._auto_backed_up_ids.discard(self._current_device.device_id)
            with self._lock:
                self._current_device = None
                self._phone_state = "waiting"
                self._phone_title = "等待連接蘋果手機"
                self._phone_channel = channel_note
                self._phone_hint = "請插上傳輸線、解鎖手機螢幕，首次連線請點選「信任這台電腦」。"
            return

        dev = devices[0]
        prev_id = self._current_device.device_id if self._current_device else None
        prev_locked = self._current_device.is_locked_or_untrusted if self._current_device else None

        with self._lock:
            self._current_device = dev
            if dev.is_locked_or_untrusted:
                self._phone_state = "locked"
                self._phone_title = dev.device_name
                self._phone_channel = f"{dev.engine_label}・等待解鎖"
                self._phone_hint = dev.status_hint
            else:
                self._phone_state = "connected"
                self._phone_title = dev.device_name
                self._phone_channel = dev.engine_label
                self._phone_hint = dev.status_hint

        if dev.is_locked_or_untrusted:
            if prev_id != dev.device_id or prev_locked is False:
                self._add_log(f"已偵測到蘋果手機，等待解鎖與信任：{dev.status_hint}", warn=True)
            return

        if prev_id != dev.device_id or prev_locked is True:
            self._add_log(f"已成功連線手機：{dev.device_name}（{dev.engine_label}）")
            self._push_toast(f"已連線：{dev.device_name}")

        if (
            bool(self._config.get("auto_start_on_connect", True))
            and not self._is_backing_up
            and dev.device_id not in self._auto_backed_up_ids
        ):
            ok, _ = self._validate_destination()
            if ok:
                self._auto_backed_up_ids.add(dev.device_id)
                self._add_log("已觸發「插上自動備份」，正在自動開始安全備份…")
                self._launch_backup(dev)
            elif prev_id != dev.device_id:
                self._add_log("提醒：已偵測到手機，但目前選定的備份目的地尚未就緒，請先確認設定再按開始。", warn=True)

    def _launch_backup(self, device: DetectedDevice) -> None:
        mode = str(self._config.get("destination_mode", "local"))
        self._cancel_backup.clear()
        with self._lock:
            self._is_backing_up = True
            self._progress_pct = 0
            self._progress_label = f"正在備份：{device.device_name}…"
            self._stats = {"scanned": 0, "photos": 0, "videos": 0, "skipped": 0, "failed": 0}

        write_csv = bool(self._config.get("generate_csv_report", True))
        write_txt = bool(self._config.get("generate_txt_report", True))

        def on_progress(cur: int, total: int, summary: BackupSessionSummary) -> None:
            pct = int((cur / total) * 100) if total > 0 else 100
            with self._lock:
                self._progress_pct = pct
                self._progress_label = f"正在處理第 {cur} / {total} 個檔案…" if total > 0 else "掃描完成"
                self._stats = {
                    "scanned": summary.total_scanned,
                    "photos": summary.copied_photos,
                    "videos": summary.copied_videos,
                    "skipped": summary.skipped_duplicates,
                    "failed": summary.failed_count,
                }

        def worker() -> None:
            try:
                if mode == "gdrive_api":
                    assert self._gdrive_account is not None
                    ledger_dir = get_app_base_dir() / "雲端防重紀錄"
                    ledger_path = ledger_dir / f"gdrive_{self._gdrive_account.account_hash}.db"
                    organizer = GoogleDriveDirectOrganizer(
                        drive_client=self._gdrive_client,
                        root_folder_name=str(self._config.get("gdrive_root_folder_name", "蘋果手機照片備份")),
                        ledger_db_path=ledger_path,
                        account_email=self._gdrive_account.email,
                        write_csv=write_csv,
                        write_txt=write_txt,
                    )
                elif mode == "external_drive":
                    organizer = BackupOrganizer(
                        backup_root=str(self._config.get("external_drive_path", "")),
                        write_csv=write_csv,
                        write_txt=write_txt,
                        destination_label="外接硬碟專屬備份區",
                    )
                elif mode == "gdrive_desktop":
                    organizer = BackupOrganizer(
                        backup_root=str(self._config.get("gdrive_desktop_path", "")),
                        write_csv=write_csv,
                        write_txt=write_txt,
                        destination_label="谷歌雲端官方虛擬磁碟",
                    )
                else:
                    organizer = BackupOrganizer(
                        backup_root=str(self._config.get("backup_root", "")),
                        write_csv=write_csv,
                        write_txt=write_txt,
                        destination_label="本機電腦資料夾",
                    )

                summary = organizer.run_backup(
                    device=device,
                    cancel_event=self._cancel_backup,
                    log_cb=lambda m: self._add_log(m, warn=("⚠" in m or "失敗" in m)),
                    progress_cb=on_progress,
                )

                with self._lock:
                    self._is_backing_up = False
                    if not summary.cancelled:
                        self._progress_pct = 100
                        self._progress_label = "備份已完成！所有照片與影片皆已安全歸檔"
                    else:
                        self._progress_label = "備份已安全停止（先前處理的檔案皆已妥善保存）"
                    self._stats = {
                        "scanned": summary.total_scanned,
                        "photos": summary.copied_photos,
                        "videos": summary.copied_videos,
                        "skipped": summary.skipped_duplicates,
                        "failed": summary.failed_count,
                    }
                    self._last_cloud_root_url = summary.cloud_root_url
                    self._last_cloud_report_url = summary.cloud_report_folder_url
                    self._last_report_path = summary.csv_report_path or summary.txt_report_path

                if summary.cloud_root_url:
                    self._start_silent_google_login()
                elif mode == "external_drive":
                    self._refresh_external_drives_internal(silent=True)

                report_note = (
                    "中文明細報表已上傳至谷歌雲端「備份明細報表」資料夾。"
                    if summary.cloud_report_folder_url
                    else "中文明細報表已儲存在備份位置內的「備份明細報表」資料夾。"
                )
                self._set_modal(
                    {
                        "title": "備份已安全停止" if summary.cancelled else "備份全部完成！",
                        "desc": f"來源：{device.device_name}｜儲存方式：{summary.destination_label}\n手機原始照片與影片完全未做任何刪除。\n{report_note}",
                        "is_error": False,
                        "has_report": bool(self._last_cloud_report_url or self._last_report_path),
                        "stats": {
                            "photos": summary.copied_photos,
                            "videos": summary.copied_videos,
                            "skipped": summary.skipped_duplicates,
                            "failed": summary.failed_count,
                        },
                    }
                )
            except Exception as exc:
                with self._lock:
                    self._is_backing_up = False
                    self._progress_label = "備份發生錯誤，請檢查連線與空間後重試"
                self._add_log(f"備份過程發生錯誤：{exc}", warn=True)
                self._set_modal(
                    {
                        "title": "備份發生錯誤",
                        "desc": f"{exc}\n\n建議檢查手機是否保持解鎖、傳輸線與外接硬碟是否接穩，以及剩餘容量是否足夠。",
                        "is_error": True,
                    }
                )

        threading.Thread(target=worker, daemon=True).start()


def main() -> None:
    _apply_windows_app_id()
    ui_path = get_ui_index_path()
    if not ui_path.exists():
        raise FileNotFoundError(f"找不到介面檔案：{ui_path}")

    ico_path = get_ui_asset_path("app_icon.ico")
    png_path = get_ui_asset_path("app_icon.png")

    api = DesktopBridgeApi()
    window = webview.create_window(
        title=APP_TITLE,
        url=ui_path.as_uri(),
        js_api=api,
        width=1080,
        height=760,
        min_size=(920, 660),
        background_color="#f5f5f7",
    )
    api.attach_window(window)

    def on_shown() -> None:
        threading.Thread(
            target=_apply_windows_window_icon,
            args=(APP_TITLE, ico_path),
            daemon=True,
        ).start()

    def on_closed() -> None:
        api.shutdown()

    window.events.shown += on_shown
    window.events.closed += on_closed
    api.start_background_services()

    start_icon = str(ico_path) if (sys.platform == "win32" and ico_path.exists()) else (str(png_path) if png_path.exists() else None)
    webview.start(debug=False, icon=start_icon)


if __name__ == "__main__":
    main()
