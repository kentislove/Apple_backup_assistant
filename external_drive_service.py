# -*- coding: utf-8 -*-
"""
跨平台外接硬碟與隨身碟自動偵測模組（第四版新功能）

功能：
1. 視窗電腦系統：
   - 透過系統硬體匯流排查詢介面，精準辨識所有「外接行動硬碟（即使系統回報為固定磁碟）」、
     「隨身碟」與「記憶卡」，同時排除電腦內建系統槽與谷歌雲端虛擬磁碟。
   - 即時讀取磁碟名稱、剩餘容量與總容量。
2. 蘋果電腦系統：
   - 自動掃描系統外接磁區目錄，排除系統內建硬碟與谷歌雲端虛擬磁區，即時讀取剩餘容量與總容量。
3. 備份前安全檢查：確認所選外接硬碟仍保持連接且可正常寫入，避免外接硬碟鬆脫造成異常。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass
class ExternalDriveInfo:
    """代表一顆已偵測到的外接硬碟或隨身碟。"""

    drive_id: str  # 例如 "G:\" 或 "/Volumes/MyPassport"
    root_path: str
    volume_label: str
    kind_label: str  # "外接硬碟" / "隨身碟" / "記憶卡"
    free_bytes: int
    total_bytes: int

    def format_dropdown_label(self) -> str:
        free_gb = self.free_bytes / (1024**3)
        total_gb = self.total_bytes / (1024**3)
        name_part = self.volume_label or "未命名外接磁碟"
        if sys.platform == "win32":
            drive_letter = self.drive_id.rstrip("\\")
            return f"{drive_letter} {name_part}（{self.kind_label}｜剩餘 {free_gb:.1f} / 共 {total_gb:.1f} 十億位元組）"
        return f"{name_part}（{self.kind_label}｜剩餘 {free_gb:.1f} / 共 {total_gb:.1f} 十億位元組）"

    def format_capacity_summary(self) -> str:
        free_gb = self.free_bytes / (1024**3)
        total_gb = self.total_bytes / (1024**3)
        warn = "　⚠ 剩餘空間偏少，請留意容量！" if free_gb < 5.0 else ""
        return f"剩餘可用約 {free_gb:.1f} 十億位元組（總容量 {total_gb:.1f} 十億位元組）{warn}"

    def suggested_backup_path(self, folder_name: str = "蘋果手機照片備份") -> str:
        clean_name = folder_name.strip() or "蘋果手機照片備份"
        return str(Path(self.root_path) / clean_name)


# ==============================================================================
# 視窗電腦外接硬碟精準偵測（免系統管理員權限）
# ==============================================================================

_IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_BUS_TYPE_USB = 7
_BUS_TYPE_SD = 12
_BUS_TYPE_MMC = 13


def _query_windows_bus_type(letter: str) -> int:
    """查詢視窗電腦磁碟的實體連接匯流排類型（7=外接傳輸線, 12=記憶卡, 13=多媒體卡）。"""
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        invalid_handle = ctypes.c_void_p(-1).value

        class _StoragePropertyQuery(ctypes.Structure):
            _fields_ = [
                ("PropertyId", wintypes.DWORD),
                ("QueryType", wintypes.DWORD),
                ("AdditionalParameters", ctypes.c_byte * 1),
            ]

        class _StorageDeviceDescriptorHeader(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.DWORD),
                ("Size", wintypes.DWORD),
                ("DeviceType", ctypes.c_byte),
                ("DeviceTypeModifier", ctypes.c_byte),
                ("RemovableMedia", ctypes.c_bool),
                ("CommandQueueing", ctypes.c_bool),
                ("VendorIdOffset", wintypes.DWORD),
                ("ProductIdOffset", wintypes.DWORD),
                ("ProductRevisionOffset", wintypes.DWORD),
                ("SerialNumberOffset", wintypes.DWORD),
                ("BusType", wintypes.DWORD),
            ]

        handle = kernel32.CreateFileW(
            f"\\\\.\\{letter}:",
            0,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if handle == invalid_handle:
            return -1
        try:
            query = _StoragePropertyQuery(0, 0)
            out_buf = ctypes.create_string_buffer(1024)
            bytes_ret = wintypes.DWORD(0)
            ok = kernel32.DeviceIoControl(
                handle,
                _IOCTL_STORAGE_QUERY_PROPERTY,
                ctypes.byref(query),
                ctypes.sizeof(query),
                out_buf,
                len(out_buf),
                ctypes.byref(bytes_ret),
                None,
            )
            if ok:
                desc = _StorageDeviceDescriptorHeader.from_buffer_copy(
                    out_buf.raw[: ctypes.sizeof(_StorageDeviceDescriptorHeader)]
                )
                return int(desc.BusType)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return -1
    return -1


def _get_windows_volume_label(drive_root: str) -> str:
    try:
        buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(drive_root),
            buf,
            len(buf),
            None,
            None,
            None,
            fs_buf,
            len(fs_buf),
        )
        return buf.value if ok else ""
    except Exception:
        return ""


def _is_google_drive_mount_windows(drive_root: str, vol_label: str) -> bool:
    low = vol_label.lower()
    if "google" in low or "雲端硬碟" in vol_label:
        return True
    p = Path(drive_root)
    if (p / "My Drive").exists() or (p / "我的雲端硬碟").exists():
        return True
    return False


def detect_external_drives() -> List[ExternalDriveInfo]:
    """跨系統自動偵測目前插入電腦的外接硬碟、隨身碟與記憶卡。"""
    drives: List[ExternalDriveInfo] = []

    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for code in range(ord("D"), ord("Z") + 1):
            letter = chr(code)
            root = f"{letter}:\\"
            drive_type = kernel32.GetDriveTypeW(root)
            # 2 = DRIVE_REMOVABLE（隨身碟/記憶卡）, 3 = DRIVE_FIXED（含現代外接硬碟）
            if drive_type not in (2, 3):
                continue

            vol_label = _get_windows_volume_label(root)
            if _is_google_drive_mount_windows(root, vol_label):
                continue

            bus_type = _query_windows_bus_type(letter)
            is_external = (drive_type == 2) or (bus_type in (_BUS_TYPE_USB, _BUS_TYPE_SD, _BUS_TYPE_MMC))
            if not is_external:
                continue

            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue

            if bus_type in (_BUS_TYPE_SD, _BUS_TYPE_MMC):
                kind_label = "記憶卡"
            elif drive_type == 2:
                kind_label = "隨身碟／外接裝置"
            else:
                kind_label = "外接硬碟"

            drives.append(
                ExternalDriveInfo(
                    drive_id=root,
                    root_path=root,
                    volume_label=vol_label,
                    kind_label=kind_label,
                    free_bytes=usage.free,
                    total_bytes=usage.total,
                )
            )

    elif sys.platform == "darwin":
        volumes_dir = Path("/Volumes")
        if volumes_dir.exists():
            root_dev = os.stat("/").st_dev
            for entry in sorted(volumes_dir.iterdir()):
                try:
                    if not entry.is_dir() or entry.is_symlink():
                        continue
                    if os.stat(entry).st_dev == root_dev:
                        continue
                    low = entry.name.lower()
                    if "googledrive" in low or "google drive" in low or "recovery" in low or "timemachine" in low:
                        continue
                    usage = shutil.disk_usage(entry)
                    drives.append(
                        ExternalDriveInfo(
                            drive_id=str(entry),
                            root_path=str(entry),
                            volume_label=entry.name,
                            kind_label="外接硬碟／隨身碟",
                            free_bytes=usage.free,
                            total_bytes=usage.total,
                        )
                    )
                except OSError:
                    continue

    return drives


def validate_external_target_path(target_path: str | Path) -> Tuple[bool, str]:
    """
    在備份開始前檢查外接硬碟路徑是否仍插在電腦上且可寫入。
    回傳：(是否就緒, 中文說明或容量資訊)
    """
    raw = str(target_path or "").strip()
    if not raw:
        return False, "尚未選擇外接硬碟位置，請先插上外接硬碟並點選「重新偵測」或「手動選擇」。"

    p = Path(raw)
    # 檢查根磁碟是否存在（視窗例如 G:\，蘋果例如 /Volumes/XXX）
    if sys.platform == "win32":
        anchor = Path(p.anchor) if p.anchor else p
        if not anchor.exists():
            return False, f"找不到外接磁碟機（{anchor}），請確認外接硬碟是否已插穩！"
    elif sys.platform == "darwin":
        parts = p.parts
        if len(parts) >= 3 and parts[1] == "Volumes":
            mount_root = Path("/") / parts[1] / parts[2]
            if not mount_root.exists():
                return False, f"找不到外接磁碟（{mount_root.name}），請確認外接硬碟是否已插穩！"

    try:
        p.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(p)
        free_gb = usage.free / (1024**3)
        total_gb = usage.total / (1024**3)
        if usage.free < 50 * 1024 * 1024:
            return False, "外接硬碟剩餘空間不足（小於五十百萬位元組），請先騰出空間再備份！"
        return True, f"外接硬碟已就緒（剩餘約 {free_gb:.1f} / 共 {total_gb:.1f} 十億位元組）"
    except PermissionError:
        return False, "外接硬碟沒有寫入權限（可能是唯讀格式），請檢查外接硬碟格式或更換資料夾！"
    except Exception as exc:
        return False, f"無法存取外接硬碟路徑：{exc}"
