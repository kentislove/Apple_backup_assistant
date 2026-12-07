# -*- coding: utf-8 -*-
"""
谷歌雲端硬碟雙模式連線模組（第二版核心新功能）

提供兩種連線谷歌雲端硬碟的方式，跨視窗電腦與蘋果電腦皆可使用：
1. 網頁直接登入上傳模式（使用官方授權視窗登入，只請求「本程式建立的資料夾與檔案」最小安全權限）：
   - 支援分段續傳（大型高畫質影片也不怕中斷或佔用大量記憶體）
   - 自動查詢雲端剩餘容量、自動建立「備份資料夾／YYYY年／MM月」雙層目錄
   - 同年月同名異檔自動加尾碼，絕不覆蓋既有檔案
2. 官方雲端虛擬磁碟機自動偵測模式（免申請任何開發者鑰匙檔）：
   - 視窗電腦自動掃描磁碟代號找出谷歌雲端硬碟「我的雲端硬碟」掛載位置
   - 蘋果電腦自動掃描系統雲端儲存目錄找出谷歌雲端硬碟掛載位置
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import mimetypes
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple


GOOGLE_DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
FOLDER_MIME = "application/vnd.google-apps.folder"


@dataclass
class DesktopDriveCandidate:
    """偵測到的谷歌雲端硬碟官方電腦版虛擬磁碟位置。"""

    label: str
    my_drive_path: str
    suggested_backup_path: str


@dataclass
class GoogleAccountInfo:
    """已登入的谷歌帳號與雲端容量資訊。"""

    email: str
    display_name: str
    used_bytes: int = 0
    limit_bytes: int = 0

    @property
    def account_hash(self) -> str:
        return hashlib.md5(self.email.lower().encode("utf-8")).hexdigest()[:12]

    def format_quota_text(self) -> str:
        if self.limit_bytes <= 0:
            used_gb = self.used_bytes / (1024**3)
            return f"已用 {used_gb:.2f} 十億位元組（無固定上限）"
        used_gb = self.used_bytes / (1024**3)
        limit_gb = self.limit_bytes / (1024**3)
        free_gb = max(0.0, (self.limit_bytes - self.used_bytes) / (1024**3))
        return f"雲端可用約 {free_gb:.1f} 十億位元組（已用 {used_gb:.1f} / 總共 {limit_gb:.1f}）"


# ==============================================================================
# 模式乙：自動偵測「谷歌雲端硬碟官方電腦版」虛擬磁碟機（免申請鑰匙）
# ==============================================================================

def _get_windows_volume_label(drive_root: str) -> str:
    try:
        buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        res = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(drive_root),
            buf,
            len(buf),
            None,
            None,
            None,
            fs_buf,
            len(fs_buf),
        )
        return buf.value if res else ""
    except Exception:
        return ""


def detect_google_drive_desktop_mounts(
    subfolder_name: str = "蘋果手機照片備份",
) -> List[DesktopDriveCandidate]:
    """跨系統自動掃描電腦是否已掛載「谷歌雲端硬碟官方電腦版」。"""
    results: List[DesktopDriveCandidate] = []
    seen_paths: Set[str] = set()

    def add_candidate(label: str, my_drive_dir: Path) -> None:
        norm = str(my_drive_dir.resolve())
        if norm in seen_paths:
            return
        seen_paths.add(norm)
        results.append(
            DesktopDriveCandidate(
                label=label,
                my_drive_path=norm,
                suggested_backup_path=str(my_drive_dir / subfolder_name),
            )
        )

    if sys.platform == "win32":
        for code in range(ord("D"), ord("Z") + 1):
            letter = chr(code)
            root = Path(f"{letter}:\\")
            if not root.exists():
                continue
            vol_label = _get_windows_volume_label(str(root))
            for sub_name in ("我的雲端硬碟", "My Drive"):
                candidate = root / sub_name
                if candidate.exists() and candidate.is_dir():
                    lbl = f"谷歌雲端硬碟（{letter} 槽：{vol_label or sub_name}）"
                    add_candidate(lbl, candidate)
                    break
            else:
                if "google" in vol_label.lower() or "雲端硬碟" in vol_label:
                    add_candidate(f"谷歌雲端硬碟（{letter} 槽：{vol_label}）", root)

        # 亦檢查使用者家目錄常見掛載位置
        home = Path.home()
        for rel in ("Google Drive/我的雲端硬碟", "Google Drive/My Drive", "我的雲端硬碟", "My Drive"):
            p = home / rel
            if p.exists() and p.is_dir():
                add_candidate("谷歌雲端硬碟（家目錄掛載）", p)

    elif sys.platform == "darwin":
        home = Path.home()
        cloud_storage = home / "Library" / "CloudStorage"
        if cloud_storage.exists():
            for entry in sorted(cloud_storage.iterdir()):
                if entry.is_dir() and "googledrive" in entry.name.lower():
                    for sub_name in ("我的雲端硬碟", "My Drive"):
                        cand = entry / sub_name
                        if cand.exists() and cand.is_dir():
                            add_candidate(f"谷歌雲端硬碟（{entry.name}）", cand)
                            break
                    else:
                        add_candidate(f"谷歌雲端硬碟（{entry.name}）", entry)

        volumes = Path("/Volumes")
        if volumes.exists():
            for entry in sorted(volumes.iterdir()):
                if entry.is_dir() and "googledrive" in entry.name.lower():
                    for sub_name in ("我的雲端硬碟", "My Drive"):
                        cand = entry / sub_name
                        if cand.exists() and cand.is_dir():
                            add_candidate(f"谷歌雲端硬碟（{entry.name}）", cand)
                            break

    return results


# ==============================================================================
# 模式甲：谷歌雲端硬碟網頁直連上傳引擎（真正不佔本機硬碟空間！）
# ==============================================================================

def is_google_drive_library_available() -> bool:
    """檢查是否已安裝谷歌雲端連線所需套件。"""
    try:
        import googleapiclient.discovery  # noqa: F401
        import google_auth_oauthlib.flow  # noqa: F401
        return True
    except Exception:
        return False


def _escape_drive_query(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDriveDirectClient:
    """封裝谷歌雲端硬碟授權登入、資料夾建立快取與大檔分段直傳。"""

    def __init__(self, credentials_path: str | Path, token_path: str | Path) -> None:
        self.credentials_path = Path(credentials_path)
        self.token_path = Path(token_path)
        self._creds = None
        self._service = None
        self._folder_cache: Dict[Tuple[str, str], str] = {}
        self._existing_names_cache: Dict[str, Set[str]] = {}

    def has_credentials_file(self) -> bool:
        return self.credentials_path.exists() and self.credentials_path.is_file()

    def _load_saved_credentials(self):
        if not self.token_path.exists():
            return None
        try:
            raw = self.token_path.read_text(encoding="utf-8").strip()
            if not raw or raw == "{}":
                return None
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_file(str(self.token_path), GOOGLE_DRIVE_SCOPES)
            return creds
        except Exception:
            return None

    def _save_credentials(self, creds) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(creds.to_json(), encoding="utf-8")

    def try_silent_connect(self) -> Optional[GoogleAccountInfo]:
        """嘗試以已存的登入憑證靜默連線（不會跳出瀏覽器）。"""
        if not is_google_drive_library_available():
            return None
        creds = self._load_saved_credentials()
        if creds is None:
            return None
        try:
            if creds.expired and creds.refresh_token:
                from google.auth.transport.requests import Request

                creds.refresh(Request())
                self._save_credentials(creds)
            if not creds.valid:
                return None
            self._creds = creds
            self._build_service()
            return self.get_account_info()
        except Exception:
            self._creds = None
            self._service = None
            return None

    def login_interactive(self) -> GoogleAccountInfo:
        """開啟系統預設瀏覽器，讓使用者登入自己的谷歌帳號並授權存取。"""
        if not is_google_drive_library_available():
            raise RuntimeError("尚未安裝谷歌雲端連線元件，請先執行啟動腳本安裝相依套件。")
        if not self.has_credentials_file():
            raise FileNotFoundError(
                "尚未設定谷歌雲端鑰匙檔！請先依照「谷歌雲端鑰匙申請圖解教學」取得免費鑰匙檔並匯入。"
            )

        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(
            str(self.credentials_path),
            GOOGLE_DRIVE_SCOPES,
        )
        creds = flow.run_local_server(
            port=0,
            prompt="consent",
            success_message="谷歌帳號登入授權成功！您可以關閉此網頁並回到備份小幫手視窗。",
        )
        self._save_credentials(creds)
        self._creds = creds
        self._build_service()
        return self.get_account_info()

    def logout(self) -> None:
        """清除本機登入憑證內容（覆寫為空物件，不刪除檔案本身）。"""
        self._creds = None
        self._service = None
        self._folder_cache.clear()
        self._existing_names_cache.clear()
        if self.token_path.exists():
            self.token_path.write_text("{}", encoding="utf-8")

    def _build_service(self) -> None:
        from googleapiclient.discovery import build

        self._service = build("drive", "v3", credentials=self._creds, cache_discovery=False)

    def ensure_ready(self) -> None:
        if self._service is not None:
            return
        info = self.try_silent_connect()
        if info is None:
            raise RuntimeError("尚未登入谷歌雲端硬碟帳號，請先在視窗中點選「登入谷歌帳號」。")

    def get_account_info(self) -> GoogleAccountInfo:
        self.ensure_ready()
        assert self._service is not None
        about = self._service.about().get(
            fields="user(emailAddress,displayName),storageQuota(usage,limit)"
        ).execute()
        user = about.get("user", {})
        quota = about.get("storageQuota", {})
        return GoogleAccountInfo(
            email=str(user.get("emailAddress", "未知帳號")),
            display_name=str(user.get("displayName", "谷歌使用者")),
            used_bytes=int(quota.get("usage", 0) or 0),
            limit_bytes=int(quota.get("limit", 0) or 0),
        )

    def reset_session_cache(self) -> None:
        """每次新備份任務前清空記憶體快取，確保與雲端最新狀態一致。"""
        self._folder_cache.clear()
        self._existing_names_cache.clear()

    def ensure_folder(self, name: str, parent_id: str = "root") -> str:
        """查詢或建立雲端資料夾，並快取其編號以加快後續上傳速度。"""
        self.ensure_ready()
        assert self._service is not None

        cache_key = (parent_id, name)
        if cache_key in self._folder_cache:
            return self._folder_cache[cache_key]

        safe_name = _escape_drive_query(name)
        q = (
            f"name = '{safe_name}' and '{parent_id}' in parents "
            f"and mimeType = '{FOLDER_MIME}' and trashed = false"
        )
        resp = self._service.files().list(
            q=q,
            spaces="drive",
            fields="files(id, name)",
            pageSize=1,
        ).execute()
        files = resp.get("files", [])
        if files:
            folder_id = str(files[0]["id"])
        else:
            metadata = {
                "name": name,
                "mimeType": FOLDER_MIME,
                "parents": [parent_id],
            }
            created = self._service.files().create(body=metadata, fields="id").execute()
            folder_id = str(created["id"])

        self._folder_cache[cache_key] = folder_id
        return folder_id

    def ensure_year_month_folder(
        self,
        root_folder_name: str,
        year_folder: str,
        month_folder: str,
    ) -> Tuple[str, str]:
        """確保「雲端根備份夾 / YYYY年 / MM月」三層目錄均存在，回傳 (根資料夾編號, 月份資料夾編號)。"""
        root_id = self.ensure_folder(root_folder_name, "root")
        year_id = self.ensure_folder(year_folder, root_id)
        month_id = self.ensure_folder(month_folder, year_id)
        return root_id, month_id

    def ensure_report_folder(self, root_folder_name: str) -> Tuple[str, str]:
        """確保「雲端根備份夾 / 備份明細報表」存在，回傳 (根資料夾編號, 報表資料夾編號)。"""
        root_id = self.ensure_folder(root_folder_name, "root")
        report_id = self.ensure_folder("備份明細報表", root_id)
        return root_id, report_id

    def _list_existing_filenames(self, folder_id: str) -> Set[str]:
        if folder_id in self._existing_names_cache:
            return self._existing_names_cache[folder_id]

        self.ensure_ready()
        assert self._service is not None
        names: Set[str] = set()
        page_token = None
        while True:
            resp = self._service.files().list(
                q=f"'{folder_id}' in parents and trashed = false",
                spaces="drive",
                fields="nextPageToken, files(name)",
                pageSize=1000,
                pageToken=page_token,
            ).execute()
            for item in resp.get("files", []):
                names.add(str(item.get("name", "")))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        self._existing_names_cache[folder_id] = names
        return names

    def pick_non_colliding_cloud_name(self, folder_id: str, filename: str) -> str:
        """若雲端該月份資料夾已有同名檔案，自動加上尾碼（_1、_2）絕不覆蓋。"""
        existing = self._list_existing_filenames(folder_id)
        if filename not in existing:
            return filename
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        idx = 1
        while True:
            cand = f"{stem}_{idx}{suffix}"
            if cand not in existing:
                return cand
            idx += 1

    def upload_file(
        self,
        local_path: Path,
        parent_folder_id: str,
        cloud_filename: str,
        mime_type: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
    ) -> str:
        """以分段串流方式將單一檔案直接上傳至谷歌雲端硬碟，回傳雲端檔案編號。"""
        self.ensure_ready()
        assert self._service is not None

        from googleapiclient.http import MediaFileUpload

        guessed_mime = mime_type or mimetypes.guess_type(str(local_path))[0] or "application/octet-stream"
        file_size = local_path.stat().st_size
        metadata = {
            "name": cloud_filename,
            "parents": [parent_folder_id],
        }

        if file_size == 0:
            created = self._service.files().create(body=metadata, fields="id").execute()
            file_id = str(created["id"])
        else:
            media = MediaFileUpload(
                str(local_path),
                mimetype=guessed_mime,
                resumable=True,
                chunksize=8 * 1024 * 1024,  # 每次 8 MB 分段上傳，支援大影片且省記憶體
            )
            request = self._service.files().create(
                body=metadata,
                media_body=media,
                fields="id",
            )
            response = None
            while response is None:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("使用者已手動中止備份")
                status, response = request.next_chunk()
                if status and progress_cb:
                    progress_cb(int(status.progress() * 100))
            file_id = str(response["id"])

        # 更新本地快取的檔名清單
        self._existing_names_cache.setdefault(parent_folder_id, set()).add(cloud_filename)
        return file_id

    @staticmethod
    def get_folder_web_url(folder_id: str) -> str:
        return f"https://drive.google.com/drive/folders/{folder_id}"
