# -*- coding: utf-8 -*-
"""
設定檔管理模組（第四版：支援本機電腦、外接硬碟、谷歌雲端直傳、谷歌虛擬磁碟四種目的地）
負責讀寫使用者的備份偏好設定，跨視窗電腦與蘋果電腦皆可正常運作。
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict


def get_app_base_dir() -> Path:
    """取得應用程式所在的根目錄（相容直接執行與打包後的獨立執行檔）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_default_backup_dir() -> str:
    """取得本機預設備份路徑（使用者家目錄下的「圖片/蘋果手機照片備份」）。"""
    home = Path.home()
    pictures_dir = home / "Pictures"
    if not pictures_dir.exists():
        pictures_dir = home
    return str(pictures_dir / "蘋果手機照片備份")


def get_default_credentials_path() -> str:
    return str(get_app_base_dir() / "google_credentials.json")


def get_default_token_path() -> str:
    return str(get_app_base_dir() / "google_token.json")


DEFAULT_CONFIG: Dict[str, Any] = {
    # 備份目的地模式："local" | "external_drive" | "gdrive_api" | "gdrive_desktop"
    "destination_mode": "local",
    "backup_root": get_default_backup_dir(),
    # 外接硬碟專屬設定
    "external_drive_path": "",
    "external_folder_name": "蘋果手機照片備份",
    # 谷歌雲端直連設定
    "gdrive_root_folder_name": "蘋果手機照片備份",
    "gdrive_credentials_path": get_default_credentials_path(),
    "gdrive_token_path": get_default_token_path(),
    # 谷歌雲端官方電腦版虛擬磁碟機設定
    "gdrive_desktop_path": "",
    # 共用行為偏好
    "auto_start_on_connect": True,
    "prefer_apple_direct": True,
    "generate_csv_report": True,
    "generate_txt_report": True,
    "last_local_source": "",
}


class ConfigManager:
    """負責載入與儲存使用者設定。"""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or (get_app_base_dir() / "user_config.json")
        self.data: Dict[str, Any] = dict(DEFAULT_CONFIG)
        self.load()

    def load(self) -> Dict[str, Any]:
        self.data = dict(DEFAULT_CONFIG)
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except Exception:
                pass
        return self.data

    def save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, auto_save: bool = True) -> None:
        self.data[key] = value
        if auto_save:
            self.save()
