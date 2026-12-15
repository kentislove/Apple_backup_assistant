# -*- coding: utf-8 -*-
"""
跨平台雙引擎蘋果手機偵測與讀取模組

支援三種來源模式：
1. 蘋果直連通道（macOS 系統原生內建連線服務即可直接運作；Windows 若有安裝蘋果官方裝置軟體亦可優先啟用）
2. 視窗免驅動內建通道（Windows 專屬備援引擎：即使未安裝任何蘋果軟體，也能透過視窗可攜式媒體介面讀取相簿）
3. 本機資料夾整理模式（跨 Windows / macOS 皆可用，適合測試或整理電腦中既有的照片與影片）

本模組對手機端「完全唯讀」，絕不執行任何刪除或修改手機檔案的指令。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import os
import platform
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


def _run_coro_blocking(coro):
    """在新 event loop 裡同步跑完一個 coroutine，相容 Py 3.12+ 與 GUI 執行緒。"""
    new_loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(new_loop)
        return new_loop.run_until_complete(coro)
    finally:
        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass
        new_loop.close()


def _run_maybe_async(fn: Callable, *args, **kwargs):
    """
    pymobiledevice3 自 4.x 起把 list_devices、create_using_usbmux 等介面改為 async，
    舊版本仍是同步回傳。此處一次吃兩種情況，避免套件升級後整個偵測迴圈噴
    `'coroutine' object is not iterable` 把 app 卡死。
    """
    result = fn(*args, **kwargs)
    if inspect.iscoroutine(result):
        return _run_coro_blocking(result)
    if inspect.isasyncgen(result):
        async def _collect():
            items = []
            async for item in result:
                items.append(item)
            return items
        return _run_coro_blocking(_collect())
    return result


class _AsyncSafeProxy:
    """
    把一個物件包起來，所有屬性讀取與方法呼叫都會：
    - 如果回傳 coroutine，自動在「指定的 event loop」上 run_until_complete 成同步值；
    - 如果回傳 async generator，自動在同一個 loop 上收齊成清單；
    - 否則原樣回傳。

    每個 session 一定要全程共用同一個 loop。pymobiledevice3 4.x 的 lockdown 建立
    之後，內部的 socket/stream Future 已經綁到建立當下的 event loop；若之後 AFC
    呼叫換到別的 loop，就會噴 `got Future <Future pending> attached to a
    different loop`。所以 proxy 建構時必須傳入 session 固定的 loop。
    """

    __slots__ = ("_inner", "_loop")

    def __init__(self, inner, loop: asyncio.AbstractEventLoop):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_loop", loop)

    def _run(self, coro):
        return self._loop.run_until_complete(coro)

    def __getattr__(self, name: str):
        attr = getattr(self._inner, name)
        if callable(attr):
            loop = self._loop
            def _wrapped(*args, **kwargs):
                result = attr(*args, **kwargs)
                if inspect.iscoroutine(result):
                    return loop.run_until_complete(result)
                if inspect.isasyncgen(result):
                    async def _collect():
                        items = []
                        async for item in result:
                            items.append(item)
                        return items
                    return loop.run_until_complete(_collect())
                return result
            return _wrapped
        if inspect.iscoroutine(attr):
            return self._loop.run_until_complete(attr)
        return attr

    def __setattr__(self, name: str, value):
        setattr(self._inner, name, value)

    def __repr__(self) -> str:
        return f"_AsyncSafeProxy({self._inner!r})"


PHOTO_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".heif",
    ".webp",
    ".gif",
    ".tif",
    ".tiff",
    ".bmp",
    ".dng",
    ".raw",
}

VIDEO_EXTS = {
    ".mov",
    ".mp4",
    ".m4v",
    ".3gp",
    ".avi",
    ".mkv",
}


def classify_media_type(filename: str) -> Optional[str]:
    """依副檔名判斷是否為照片或影片；非媒體檔案回傳 None。"""
    ext = Path(filename).suffix.lower()
    if ext in PHOTO_EXTS:
        return "照片"
    if ext in VIDEO_EXTS:
        return "影片"
    return None


@dataclass
class DetectedDevice:
    """代表一台已偵測到的來源裝置（蘋果手機或本機資料夾）。"""

    device_id: str
    device_name: str
    engine_type: str  # "apple_afc" | "windows_mtp" | "local_folder"
    engine_label: str
    is_locked_or_untrusted: bool = False
    status_hint: str = "已連線，隨時可開始備份"
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RemoteMediaItem:
    """代表來源裝置上的一張照片或一部影片。"""

    name: str
    rel_path: str
    media_type: str  # "照片" | "影片"
    size_bytes: int = 0
    mtime: Optional[float] = None
    native_ref: Any = None


class BaseDeviceSession:
    """單次備份連線工作階段介面（統一不同引擎的掃描與讀取方式）。"""

    def __init__(self, device: DetectedDevice) -> None:
        self.device = device

    def __enter__(self) -> "BaseDeviceSession":
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def list_media(
        self,
        cancel_event: Optional[threading.Event] = None,
        progress_cb=None,
    ) -> List[RemoteMediaItem]:
        raise NotImplementedError

    def pull_to_staging(
        self,
        item: RemoteMediaItem,
        staging_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> Path:
        """將單一檔案安全複製到暫存資料夾，回傳複製後的本機完整路徑。"""
        raise NotImplementedError


# ==============================================================================
# 引擎一：蘋果直連高速通道（透過 pymobiledevice3 連線至蘋果內建服務）
# ==============================================================================

def is_apple_afc_library_available() -> bool:
    """檢查目前環境是否已安裝蘋果直連所需模組。"""
    try:
        import pymobiledevice3  # noqa: F401
        return True
    except Exception:
        return False


def detect_apple_afc_devices() -> Tuple[List[DetectedDevice], Optional[str]]:
    """
    掃描透過傳輸線連接的蘋果手機（蘋果電腦與視窗電腦皆適用）。
    回傳：(偵測到的裝置清單, 系統提示訊息或 None)
    """
    if not is_apple_afc_library_available():
        return [], "尚未安裝蘋果直連模組"

    devices: List[DetectedDevice] = []
    try:
        from pymobiledevice3.usbmux import list_devices
        from pymobiledevice3.lockdown import create_using_usbmux
    except Exception as exc:
        return [], f"載入蘋果直連模組失敗：{exc}"

    try:
        usb_list = _run_maybe_async(list_devices)
    except Exception:
        # 視窗電腦若未安裝蘋果官方連線程式，此處會連不到服務，屬於正常情況，交由備援引擎處理
        return [], "本機未啟動蘋果連線服務"

    for dev in usb_list:
        conn_type = getattr(dev, "connection_type", "")
        if conn_type and str(conn_type).upper() != "USB":
            continue
        serial = getattr(dev, "serial", "")
        if not serial:
            continue

        try:
            lockdown = _run_maybe_async(create_using_usbmux, serial=serial, autopair=True)
            dev_name = (
                getattr(lockdown, "display_name", None)
                or getattr(lockdown, "all_values", {}).get("DeviceName")
                or "蘋果手機"
            )
            devices.append(
                DetectedDevice(
                    device_id=f"afc_{serial}",
                    device_name=str(dev_name),
                    engine_type="apple_afc",
                    engine_label="蘋果直連高速通道",
                    is_locked_or_untrusted=False,
                    status_hint="已連線並完成信任驗證，隨時可高速備份",
                    extra={"serial": serial},
                )
            )
        except Exception as exc:
            err_msg = str(exc).lower()
            if any(k in err_msg for k in ("pair", "trust", "password", "lock", "denied")):
                hint = "已偵測到蘋果手機，請先解鎖螢幕並在手機畫面上點選「信任這台電腦」"
            else:
                hint = "已偵測到蘋果手機，但尚未完成連線握手，請解鎖手機並確認信任此電腦"
            devices.append(
                DetectedDevice(
                    device_id=f"afc_{serial}",
                    device_name="蘋果手機（等待解鎖與信任）",
                    engine_type="apple_afc",
                    engine_label="蘋果直連高速通道",
                    is_locked_or_untrusted=True,
                    status_hint=hint,
                    extra={"serial": serial},
                )
            )

    return devices, None


class AppleAfcSession(BaseDeviceSession):
    """透過蘋果直連服務讀取 /DCIM 相簿內容。"""

    def __init__(self, device: DetectedDevice) -> None:
        super().__init__(device)
        self._lockdown = None
        self._afc = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def open(self) -> None:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService

        serial = self.device.extra.get("serial")

        # 關鍵：一個 session 從頭到尾只用同一個 event loop。lockdown 的
        # socket Future 一旦綁上這個 loop，之後 AFC 的 exists/listdir/stat/
        # fopen/fread/fclose/get_file_contents 全部都要用同一個 loop 呼叫，
        # 否則會噴 `got Future <Future pending> attached to a different loop`。
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        def _call(fn, *args, **kwargs):
            r = fn(*args, **kwargs)
            if inspect.iscoroutine(r):
                return self._loop.run_until_complete(r)
            return r

        raw_lockdown = _call(create_using_usbmux, serial=serial, autopair=True)
        raw_afc = _call(AfcService, lockdown=raw_lockdown)

        self._lockdown = _AsyncSafeProxy(raw_lockdown, self._loop)
        self._afc = _AsyncSafeProxy(raw_afc, self._loop)

    def close(self) -> None:
        for obj in (self._afc, self._lockdown):
            if obj is not None:
                try:
                    close_fn = getattr(obj, "close", None)
                    if callable(close_fn):
                        close_fn()
                except Exception:
                    pass
        self._afc = None
        self._lockdown = None
        if self._loop is not None:
            try:
                if not self._loop.is_closed():
                    self._loop.close()
            except Exception:
                pass
            try:
                asyncio.set_event_loop(None)
            except Exception:
                pass
            self._loop = None

    def _parse_stat_time(self, st) -> Optional[float]:
        if st is None:
            return None
        if isinstance(st, dict):
            raw = st.get("st_mtime")
        else:
            raw = getattr(st, "st_mtime", None)
            if raw is None:
                try:
                    raw = st["st_mtime"]
                except Exception:
                    raw = None
        if raw is None:
            return None
        if isinstance(raw, datetime):
            return raw.timestamp()
        try:
            val = float(raw)
            # 某些版本回傳奈秒，需換算為秒
            if val > 1e14:
                val /= 1e9
            elif val > 1e11:
                val /= 1e3
            return val
        except Exception:
            return None

    def _stat_get(self, st, key: str, default=None):
        """stat 結果新舊版 pymobiledevice3 兩種格式都能讀。
        舊版回 dict、新版可能回 object 或不同 key，一次吃光。"""
        if st is None:
            return default
        if isinstance(st, dict):
            return st.get(key, default)
        v = getattr(st, key, None)
        if v is not None:
            return v
        try:
            return st[key]
        except Exception:
            return default

    def list_media(
        self,
        cancel_event: Optional[threading.Event] = None,
        progress_cb=None,
    ) -> List[RemoteMediaItem]:
        assert self._afc is not None, "尚未開啟蘋果直連工作階段"
        items: List[RemoteMediaItem] = []

        def _log(msg: str) -> None:
            if progress_cb:
                try:
                    progress_cb(msg)
                except Exception:
                    pass

        root_dir = "/DCIM"
        try:
            exists = self._afc.exists(root_dir)
            _log(f"[除錯] exists(/DCIM) = {exists!r}")
        except Exception as e:
            _log(f"[除錯] exists(/DCIM) 失敗：{type(e).__name__}: {e}")
            exists = True
        if not exists:
            _log("[除錯] /DCIM 不存在，備份中止。")
            return items

        stack = [root_dir]
        visited_dirs = 0
        total_entries = 0
        while stack:
            if cancel_event and cancel_event.is_set():
                break
            current = stack.pop()
            visited_dirs += 1
            try:
                entries = self._afc.listdir(current)
                if visited_dirs <= 3:
                    sample = list(entries)[:5] if entries is not None else None
                    _log(f"[除錯] listdir({current}) 回傳型別={type(entries).__name__}，前 5 筆={sample}")
                    entries = list(entries) if entries is not None else []
            except Exception as e:
                _log(f"[除錯] listdir({current}) 失敗：{type(e).__name__}: {e}")
                continue

            for entry in entries:
                if cancel_event and cancel_event.is_set():
                    break
                if entry in (".", ".."):
                    continue
                total_entries += 1
                full_remote = f"{current.rstrip('/')}/{entry}"
                try:
                    st = self._afc.stat(full_remote)
                    if total_entries <= 3:
                        _log(f"[除錯] stat({full_remote}) 型別={type(st).__name__}，內容={st!r}")
                except Exception as e:
                    _log(f"[除錯] stat({full_remote}) 失敗：{type(e).__name__}: {e}")
                    continue

                ifmt = str(self._stat_get(st, "st_ifmt", ""))
                if ifmt == "S_IFDIR" or ifmt.endswith("DIR"):
                    stack.append(full_remote)
                    continue

                media_type = classify_media_type(entry)
                if not media_type:
                    continue

                size_bytes = int(self._stat_get(st, "st_size", 0) or 0)
                mtime = self._parse_stat_time(st)
                rel_path = full_remote.lstrip("/")
                items.append(
                    RemoteMediaItem(
                        name=entry,
                        rel_path=rel_path,
                        media_type=media_type,
                        size_bytes=size_bytes,
                        mtime=mtime,
                        native_ref=full_remote,
                    )
                )
                if progress_cb and len(items) % 25 == 0:
                    progress_cb(f"已掃描 {len(items)} 個照片與影片檔案…")

        _log(f"[除錯] 掃描結束：訪問資料夾 {visited_dirs} 個、檢視項目 {total_entries} 個、符合媒體 {len(items)} 個。")
        items.sort(key=lambda x: x.rel_path)
        return items

    def pull_to_staging(
        self,
        item: RemoteMediaItem,
        staging_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> Path:
        assert self._afc is not None, "尚未開啟蘋果直連工作階段"
        staging_dir.mkdir(parents=True, exist_ok=True)
        out_path = staging_dir / item.name
        remote_path = str(item.native_ref)

        # 優先採用分塊串流讀取，大型高畫質影片也不佔用大量記憶體
        chunk_size = 4 * 1024 * 1024  # 每次讀取 4 MB
        if hasattr(self._afc, "fopen") and hasattr(self._afc, "fread") and hasattr(self._afc, "fclose"):
            handle = self._afc.fopen(remote_path, "r")
            try:
                with open(out_path, "wb") as f:
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("使用者已手動中止備份")
                        data = self._afc.fread(handle, chunk_size)
                        if not data:
                            break
                        f.write(data)
            finally:
                try:
                    self._afc.fclose(handle)
                except Exception:
                    pass
        else:
            # 備援介面：若套件版本未提供分段讀取則改用整檔讀取
            data = self._afc.get_file_contents(remote_path)
            with open(out_path, "wb") as f:
                f.write(data)

        return out_path


# ==============================================================================
# 引擎二：視窗內建免驅動通道（Windows 專屬，透過系統可攜式裝置介面）
# ==============================================================================

def is_windows_mtp_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import pythoncom  # noqa: F401
        import win32com.client  # noqa: F401
        return True
    except Exception:
        return False


def _is_apple_device_name(name: str) -> bool:
    lower = name.lower()
    return any(key in lower for key in ("iphone", "ipad", "apple"))


def _com_date_to_timestamp(raw_date: Any) -> Optional[float]:
    if raw_date is None:
        return None
    try:
        # pywintypes.datetime 具備 year, month, day, hour, minute, second 屬性
        dt = datetime(
            int(raw_date.year),
            int(raw_date.month),
            int(raw_date.day),
            int(raw_date.hour),
            int(raw_date.minute),
            int(raw_date.second),
        )
        if dt.year < 1980:
            return None
        return dt.timestamp()
    except Exception:
        return None


def detect_windows_mtp_devices() -> List[DetectedDevice]:
    """透過視窗系統「這台電腦」偵測已插入的蘋果手機，完全免安裝蘋果官方驅動。"""
    if not is_windows_mtp_available():
        return []

    import pythoncom
    import win32com.client

    devices: List[DetectedDevice] = []
    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("Shell.Application")
        computer = shell.NameSpace(17)  # 17 = 這台電腦
        if computer is None:
            return []

        for item in computer.Items():
            try:
                name = str(item.Name or "")
                path_str = str(item.Path or "")
            except Exception:
                continue

            if not _is_apple_device_name(name):
                continue

            # 以裝置路徑產生穩定代號（同一台手機重複插拔能對上歷史紀錄）
            dev_hash = hashlib.md5(f"{name}|{path_str}".encode("utf-8", errors="ignore")).hexdigest()[:12]
            device_id = f"mtp_{dev_hash}"

            folder = None
            child_count = 0
            has_dcim = False
            try:
                folder = item.GetFolder
                if folder is not None:
                    children = list(folder.Items())
                    child_count = len(children)
                    for child in children:
                        sub_folder = child.GetFolder
                        if sub_folder is not None:
                            for sub_item in sub_folder.Items():
                                if str(sub_item.Name or "").upper() == "DCIM":
                                    has_dcim = True
                                    break
                        if has_dcim:
                            break
            except Exception:
                child_count = 0

            if child_count == 0:
                devices.append(
                    DetectedDevice(
                        device_id=device_id,
                        device_name=name,
                        engine_type="windows_mtp",
                        engine_label="視窗內建免驅動通道",
                        is_locked_or_untrusted=True,
                        status_hint="已偵測到蘋果手機，但尚未解鎖或尚未點選「信任」，請解鎖手機後稍候數秒",
                        extra={"com_name": name, "com_path": path_str},
                    )
                )
            else:
                hint = (
                    "已連線（免驅動模式），隨時可開始備份"
                    if has_dcim
                    else "已連線（免驅動模式），若找不到相簿請確認手機已解鎖並允許存取照片"
                )
                devices.append(
                    DetectedDevice(
                        device_id=device_id,
                        device_name=name,
                        engine_type="windows_mtp",
                        engine_label="視窗內建免驅動通道",
                        is_locked_or_untrusted=False,
                        status_hint=hint,
                        extra={"com_name": name, "com_path": path_str},
                    )
                )
    finally:
        pythoncom.CoUninitialize()

    return devices


class WindowsMtpSession(BaseDeviceSession):
    """在單一背景執行緒中安全管理視窗可攜式媒體介面（COM STA）的工作階段。"""

    def __init__(self, device: DetectedDevice) -> None:
        super().__init__(device)
        self._shell = None
        self._device_folder = None
        self._co_initialized = False

    def open(self) -> None:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        self._co_initialized = True
        self._shell = win32com.client.Dispatch("Shell.Application")
        computer = self._shell.NameSpace(17)
        target_name = self.device.extra.get("com_name", "")
        target_path = self.device.extra.get("com_path", "")

        for item in computer.Items():
            try:
                if str(item.Path or "") == target_path or str(item.Name or "") == target_name:
                    self._device_folder = item.GetFolder
                    break
            except Exception:
                continue

        if self._device_folder is None:
            raise RuntimeError("找不到已連接的蘋果手機，請確認傳輸線是否鬆脫或手機是否已上鎖。")

    def close(self) -> None:
        self._device_folder = None
        self._shell = None
        if self._co_initialized:
            import pythoncom

            pythoncom.CoUninitialize()
            self._co_initialized = False

    def _find_dcim_folders(self) -> List[Any]:
        """尋找手機「內部儲存空間」底下的 DCIM 相簿資料夾。"""
        dcim_folders: List[Any] = []
        if self._device_folder is None:
            return dcim_folders

        for storage_item in self._device_folder.Items():
            try:
                storage_folder = storage_item.GetFolder
                if storage_folder is None:
                    continue
                for sub_item in storage_folder.Items():
                    if str(sub_item.Name or "").upper() == "DCIM":
                        dcim = sub_item.GetFolder
                        if dcim is not None:
                            dcim_folders.append(dcim)
            except Exception:
                continue
        return dcim_folders

    def list_media(
        self,
        cancel_event: Optional[threading.Event] = None,
        progress_cb=None,
    ) -> List[RemoteMediaItem]:
        items: List[RemoteMediaItem] = []
        dcim_folders = self._find_dcim_folders()
        if not dcim_folders:
            return items

        def walk_folder(folder_obj: Any, prefix: str) -> None:
            if cancel_event and cancel_event.is_set():
                return
            try:
                folder_items = list(folder_obj.Items())
            except Exception:
                return

            for child in folder_items:
                if cancel_event and cancel_event.is_set():
                    return
                try:
                    name = str(child.Name or "")
                    is_folder = bool(child.IsFolder)
                except Exception:
                    continue

                rel = f"{prefix}/{name}" if prefix else name
                if is_folder:
                    try:
                        sub_folder = child.GetFolder
                        if sub_folder is not None:
                            walk_folder(sub_folder, rel)
                    except Exception:
                        continue
                    continue

                media_type = classify_media_type(name)
                if not media_type:
                    continue

                size_bytes = 0
                try:
                    size_bytes = int(child.Size or 0)
                except Exception:
                    size_bytes = 0

                mtime = None
                try:
                    mtime = _com_date_to_timestamp(child.ModifyDate)
                except Exception:
                    mtime = None

                items.append(
                    RemoteMediaItem(
                        name=name,
                        rel_path=rel,
                        media_type=media_type,
                        size_bytes=size_bytes,
                        mtime=mtime,
                        native_ref=child,
                    )
                )
                if progress_cb and len(items) % 25 == 0:
                    progress_cb(f"已掃描 {len(items)} 個照片與影片檔案…")

        for dcim in dcim_folders:
            walk_folder(dcim, "DCIM")

        items.sort(key=lambda x: x.rel_path)
        return items

    def pull_to_staging(
        self,
        item: RemoteMediaItem,
        staging_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> Path:
        if self._shell is None:
            raise RuntimeError("視窗可攜式裝置連線尚未開啟。")

        staging_dir.mkdir(parents=True, exist_ok=True)
        dest_ns = self._shell.NameSpace(str(staging_dir.resolve()))
        if dest_ns is None:
            raise RuntimeError(f"無法存取暫存資料夾：{staging_dir}")

        # 旗標 4=不跳進度窗, 16=自動允許覆蓋暫存檔, 1024=不彈出系統錯誤視窗
        dest_ns.CopyHere(item.native_ref, 4 | 16 | 1024)

        # 等待視窗可攜式介面非同步複製完成，確認檔案已落盤且大小穩定
        expected_path = staging_dir / item.name
        deadline = time.time() + 600.0  # 單一大影片最長等待 10 分鐘
        last_size = -1
        stable_rounds = 0

        while time.time() < deadline:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("使用者已手動中止備份")

            candidate = expected_path
            if not candidate.exists():
                # 某些情境下視窗會幫副檔名做大小寫調整，掃描暫存子夾找唯一檔案
                found = [p for p in staging_dir.iterdir() if p.is_file()]
                if found:
                    candidate = found[0]

            if candidate.exists():
                try:
                    cur_size = candidate.stat().st_size
                except OSError:
                    cur_size = -1

                if cur_size > 0 and cur_size == last_size:
                    # 再嘗試以讀取模式開啟，確保系統已經寫完並釋放檔案鎖定
                    try:
                        with open(candidate, "rb") as f:
                            f.read(16)
                        stable_rounds += 1
                    except OSError:
                        stable_rounds = 0
                else:
                    last_size = cur_size
                    stable_rounds = 0

                if stable_rounds >= 2:
                    return candidate

            time.sleep(0.25)

        raise TimeoutError(f"從手機複製檔案逾時：{item.name}（請確認手機螢幕未上鎖且傳輸線穩固）")


# ==============================================================================
# 引擎三：本機資料夾整理模式（跨平台共用，方便測試或整理既有照片）
# ==============================================================================

def create_local_folder_device(folder_path: str | Path) -> DetectedDevice:
    folder = Path(folder_path).resolve()
    folder_hash = hashlib.md5(str(folder).encode("utf-8", errors="ignore")).hexdigest()[:12]
    return DetectedDevice(
        device_id=f"local_{folder_hash}",
        device_name=f"本機資料夾：{folder.name}",
        engine_type="local_folder",
        engine_label="本機資料夾整理模式",
        is_locked_or_untrusted=False,
        status_hint=f"來源位置：{folder}",
        extra={"folder_path": str(folder)},
    )


class LocalFolderSession(BaseDeviceSession):
    """掃描指定本機資料夾內的照片與影片並安全複製整理。"""

    def list_media(
        self,
        cancel_event: Optional[threading.Event] = None,
        progress_cb=None,
    ) -> List[RemoteMediaItem]:
        root = Path(self.device.extra["folder_path"]).resolve()
        items: List[RemoteMediaItem] = []
        if not root.exists():
            return items

        for dirpath, _dirnames, filenames in os.walk(root):
            if cancel_event and cancel_event.is_set():
                break
            for fname in filenames:
                if cancel_event and cancel_event.is_set():
                    break
                media_type = classify_media_type(fname)
                if not media_type:
                    continue
                full_path = Path(dirpath) / fname
                try:
                    st = full_path.stat()
                except OSError:
                    continue
                rel_path = str(full_path.relative_to(root)).replace("\\", "/")
                items.append(
                    RemoteMediaItem(
                        name=fname,
                        rel_path=rel_path,
                        media_type=media_type,
                        size_bytes=st.st_size,
                        mtime=st.st_mtime,
                        native_ref=full_path,
                    )
                )
                if progress_cb and len(items) % 50 == 0:
                    progress_cb(f"已掃描 {len(items)} 個本機媒體檔案…")

        items.sort(key=lambda x: x.rel_path)
        return items

    def pull_to_staging(
        self,
        item: RemoteMediaItem,
        staging_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> Path:
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("使用者已手動中止備份")
        staging_dir.mkdir(parents=True, exist_ok=True)
        src = Path(item.native_ref)
        dst = staging_dir / item.name
        shutil.copy2(src, dst)
        return dst


# ==============================================================================
# 統一裝置管理器（自動判斷作業系統與雙引擎切換）
# ==============================================================================

class DeviceManager:
    """根據作業系統與已安裝元件，自動挑選最適合的引擎偵測蘋果手機。"""

    @staticmethod
    def get_os_summary() -> str:
        sys_name = platform.system()
        if sys_name == "Darwin":
            return "蘋果電腦系統"
        if sys_name == "Windows":
            return "視窗電腦系統"
        return "其他桌面系統"

    @staticmethod
    def scan_iphones(prefer_apple_direct: bool = True) -> Tuple[List[DetectedDevice], str]:
        """
        自動掃描目前插在電腦上的蘋果手機。
        回傳：(偵測到的裝置列表, 系統通道狀態說明)
        """
        found: List[DetectedDevice] = []
        notes: List[str] = []

        # 1. 先嘗試蘋果直連引擎（macOS 必走此引擎；Windows 有裝蘋果軟體時也會走此引擎）
        if prefer_apple_direct:
            afc_devices, afc_note = detect_apple_afc_devices()
            if afc_devices:
                found.extend(afc_devices)
            elif afc_note:
                notes.append(afc_note)

        # 2. 若在 Windows 上，且直連通道沒有找到已就緒的手機，自動切換視窗免驅動內建通道
        has_ready_afc = any(not d.is_locked_or_untrusted for d in found)
        if sys.platform == "win32" and not has_ready_afc:
            mtp_devices = detect_windows_mtp_devices()
            if mtp_devices:
                # 若直連通道只有鎖定提示，但視窗免驅動通道已就緒，優先採用就緒的通道
                if any(not d.is_locked_or_untrusted for d in mtp_devices):
                    found = mtp_devices
                elif not found:
                    found = mtp_devices

        if found:
            active_engine = found[0].engine_label
            return found, f"目前啟用通道：{active_engine}"

        if sys.platform == "darwin" and not is_apple_afc_library_available():
            return [], "蘋果電腦需先執行一次啟動腳本安裝直連元件，即可直接讀取蘋果手機"

        if sys.platform == "win32":
            return [], "已就緒（支援視窗免驅動通道與蘋果直連雙引擎自動切換）"

        return [], "已就緒（蘋果直連通道待命中）"

    @staticmethod
    def open_session(device: DetectedDevice) -> BaseDeviceSession:
        if device.engine_type == "apple_afc":
            return AppleAfcSession(device)
        if device.engine_type == "windows_mtp":
            return WindowsMtpSession(device)
        if device.engine_type == "local_folder":
            return LocalFolderSession(device)
        raise ValueError(f"不支援的裝置引擎類型：{device.engine_type}")
