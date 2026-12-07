# -*- coding: utf-8 -*-
"""
媒體日期解析與雙層年/月歸檔核心模組（第二版：支援本機、官方雲端磁碟與谷歌雲端直傳省空間模式）

功能：
1. 精準讀取照片內建拍攝時間（支援一般相片與蘋果高效率相片格式）。
2. 純程式讀取蘋果手機影片內建建立時間（跳讀影片標頭區塊，免裝額外工具，支援大影片秒讀）。
3. 本機／官方雲端虛擬磁碟機歸檔器（BackupOrganizer）：雙層「YYYY年/MM月」資料夾歸檔與防重。
4. 谷歌雲端硬碟直傳省空間歸檔器（GoogleDriveDirectOrganizer）：
   - 一次只從手機抓「單一檔案」到系統暫存區 → 讀取拍攝日期 → 分段直傳谷歌雲端硬碟 → 立刻釋放暫存區！
   - 電腦硬碟僅保留極小的防重資料庫（幾乎不佔空間），中文明細報表亦直接上傳至雲端「備份明細報表」資料夾。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Tuple

from backup_ledger import BackupLedger, BackupRecordItem, BackupSessionSummary
from device_detector import DetectedDevice, DeviceManager

# 嘗試註冊蘋果高效率相片（HEIC/HEIF）解碼器
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:
    pass


QUICKTIME_EPOCH_OFFSET = 2082844800  # 1904-01-01 至 1970-01-01 的秒數差


def _parse_exif_datetime_str(raw: str) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned[:19], fmt)
            if 1990 <= dt.year <= 2100:
                return dt
        except ValueError:
            continue
    return None


def extract_photo_taken_datetime(file_path: Path) -> Optional[datetime]:
    """從照片檔案讀取內建拍攝時間。"""
    try:
        from PIL import Image
    except Exception:
        return None

    try:
        with Image.open(file_path) as img:
            exif = img.getexif()
            if not exif:
                return None

            try:
                exif_ifd = exif.get_ifd(0x8769)
            except Exception:
                exif_ifd = {}

            for tag_id in (36867, 36868):
                val = exif_ifd.get(tag_id) if isinstance(exif_ifd, dict) else None
                if val:
                    parsed = _parse_exif_datetime_str(str(val))
                    if parsed:
                        return parsed

            for tag_id in (36867, 36868, 306):
                val = exif.get(tag_id)
                if val:
                    parsed = _parse_exif_datetime_str(str(val))
                    if parsed:
                        return parsed
    except Exception:
        return None

    return None


def extract_video_creation_datetime(file_path: Path) -> Optional[datetime]:
    """純程式解析蘋果手機影片（MOV / MP4 / M4V）內部的 moov -> mvhd 建立時間區塊。"""
    try:
        file_size = file_path.stat().st_size
        with open(file_path, "rb") as f:
            pos = 0
            moov_start = None
            moov_end = None

            while pos + 8 <= file_size:
                f.seek(pos)
                header = f.read(8)
                if len(header) < 8:
                    break
                box_size, box_type = struct.unpack(">I4s", header)
                header_len = 8

                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif box_size == 0:
                    box_size = file_size - pos

                if box_size < header_len:
                    break

                if box_type == b"moov":
                    moov_start = pos + header_len
                    moov_end = min(pos + box_size, file_size)
                    break

                pos += box_size

            if moov_start is None or moov_end is None:
                return None

            pos = moov_start
            while pos + 8 <= moov_end:
                f.seek(pos)
                header = f.read(8)
                if len(header) < 8:
                    break
                box_size, box_type = struct.unpack(">I4s", header)
                header_len = 8

                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif box_size == 0:
                    box_size = moov_end - pos

                if box_size < header_len:
                    break

                if box_type == b"mvhd":
                    f.seek(pos + header_len)
                    ver_flags = f.read(4)
                    if len(ver_flags) < 4:
                        return None
                    version = ver_flags[0]
                    if version == 0:
                        raw_ts = f.read(4)
                        if len(raw_ts) < 4:
                            return None
                        qt_seconds = struct.unpack(">I", raw_ts)[0]
                    elif version == 1:
                        raw_ts = f.read(8)
                        if len(raw_ts) < 8:
                            return None
                        qt_seconds = struct.unpack(">Q", raw_ts)[0]
                    else:
                        return None

                    if qt_seconds > QUICKTIME_EPOCH_OFFSET:
                        unix_ts = qt_seconds - QUICKTIME_EPOCH_OFFSET
                        dt = datetime.fromtimestamp(unix_ts)
                        if 1995 <= dt.year <= 2100:
                            return dt
                    return None

                pos += box_size
    except Exception:
        return None

    return None


def resolve_taken_datetime(
    local_file: Path,
    media_type: str,
    remote_mtime: Optional[float] = None,
) -> Tuple[datetime, str]:
    """綜合決定單一檔案的真實拍攝時間。"""
    if media_type == "照片":
        dt = extract_photo_taken_datetime(local_file)
        if dt:
            return dt, "照片內建拍攝時間"
    elif media_type == "影片":
        dt = extract_video_creation_datetime(local_file)
        if dt:
            return dt, "影片內建錄製時間"

    if remote_mtime is not None:
        try:
            dt = datetime.fromtimestamp(remote_mtime)
            if 1995 <= dt.year <= 2100:
                return dt, "手機檔案修改時間"
        except Exception:
            pass

    try:
        dt = datetime.fromtimestamp(local_file.stat().st_mtime)
        if 1995 <= dt.year <= 2100:
            return dt, "檔案系統時間"
    except Exception:
        pass

    return datetime.now(), "備份當下時間（原檔無拍攝日期）"


def compute_sha256(file_path: Path, cancel_event: Optional[threading.Event] = None) -> str:
    """以分段串流方式計算檔案內容指紋（SHA-256）。"""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("使用者已手動中止備份")
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def pick_non_colliding_path(target_dir: Path, filename: str) -> Path:
    """若同年月資料夾已有同名但內容不同的檔案，自動加上尾碼絕不覆蓋。"""
    candidate = target_dir / filename
    if not candidate.exists():
        return candidate

    stem = Path(filename).stem
    suffix = Path(filename).suffix
    idx = 1
    while True:
        candidate = target_dir / f"{stem}_{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


# ==============================================================================
# 歸檔器甲：本機資料夾 / 外接硬碟 / 谷歌官方虛擬磁碟機
# ==============================================================================

class BackupOrganizer:
    """將手機或本機來源的照片與影片歸檔到本機／外接硬碟／官方雲端虛擬磁碟機。"""

    def __init__(
        self,
        backup_root: str | Path,
        write_csv: bool = True,
        write_txt: bool = True,
        destination_label: str = "本機或外接硬碟資料夾",
    ) -> None:
        self.backup_root = Path(backup_root).resolve()
        self.write_csv = write_csv
        self.write_txt = write_txt
        self.destination_label = destination_label
        self.ledger = BackupLedger(backup_root=self.backup_root, verify_local_exists=True)

    def run_backup(
        self,
        device: DetectedDevice,
        cancel_event: Optional[threading.Event] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        progress_cb: Optional[Callable[[int, int, BackupSessionSummary], None]] = None,
    ) -> BackupSessionSummary:
        summary = BackupSessionSummary(
            session_start=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            device_name=device.device_name,
            engine_name=device.engine_label,
            destination_label=self.destination_label,
            backup_root=str(self.backup_root),
        )

        def emit_log(msg: str) -> None:
            if log_cb:
                log_cb(msg)

        emit_log(f"開始連線裝置：{device.device_name}（使用：{device.engine_label}）")
        emit_log(f"儲存方式：{self.destination_label} → {self.backup_root}")

        with DeviceManager.open_session(device) as session:
            emit_log("正在掃描照片與影片清單，請保持手機螢幕解鎖與連線穩定…")
            items = session.list_media(cancel_event=cancel_event, progress_cb=emit_log)
            summary.total_scanned = len(items)
            emit_log(f"掃描完成，共找到 {len(items)} 個照片與影片檔案。")

            if progress_cb:
                progress_cb(0, len(items), summary)

            with tempfile.TemporaryDirectory(prefix="iphone_backup_stage_") as tmp_root_str:
                tmp_root = Path(tmp_root_str)

                for idx, item in enumerate(items, start=1):
                    if cancel_event and cancel_event.is_set():
                        summary.cancelled = True
                        emit_log("收到停止指令，已安全中止後續備份（先前完成的檔案均已妥善保存）。")
                        break

                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    existing_rel = self.ledger.is_already_backed_up_fast(
                        device_id=device.device_id,
                        original_name=item.name,
                        file_size=item.size_bytes,
                        source_rel_path=item.rel_path,
                    )
                    if existing_rel:
                        summary.skipped_duplicates += 1
                        summary.records.append(
                            BackupRecordItem(
                                backup_time=now_str,
                                media_type=item.media_type,
                                original_name=item.name,
                                taken_date="（沿用先前紀錄）",
                                dest_folder=str(Path(existing_rel).parent).replace("\\", "/"),
                                dest_filename=Path(existing_rel).name,
                                file_size_bytes=item.size_bytes,
                                status="重複跳過",
                                note="資料庫比對已備份過，直接跳過未重複傳輸",
                                device_id=device.device_id,
                                source_rel_path=item.rel_path,
                                dest_rel_path=existing_rel,
                            )
                        )
                        if progress_cb:
                            progress_cb(idx, len(items), summary)
                        continue

                    item_stage_dir = tmp_root / f"item_{idx}"
                    try:
                        staged_path = session.pull_to_staging(
                            item=item,
                            staging_dir=item_stage_dir,
                            cancel_event=cancel_event,
                        )
                        actual_size = staged_path.stat().st_size

                        file_hash = compute_sha256(staged_path, cancel_event=cancel_event)
                        dup_rel = self.ledger.find_by_hash(file_hash)
                        if dup_rel:
                            summary.skipped_duplicates += 1
                            summary.records.append(
                                BackupRecordItem(
                                    backup_time=now_str,
                                    media_type=item.media_type,
                                    original_name=item.name,
                                    taken_date="（沿用先前紀錄）",
                                    dest_folder=str(Path(dup_rel).parent).replace("\\", "/"),
                                    dest_filename=Path(dup_rel).name,
                                    file_size_bytes=actual_size,
                                    status="重複跳過",
                                    note="內容指紋完全相同，已存在於備份區故跳過",
                                    device_id=device.device_id,
                                    source_rel_path=item.rel_path,
                                    file_hash=file_hash,
                                    dest_rel_path=dup_rel,
                                )
                            )
                            shutil.rmtree(item_stage_dir, ignore_errors=True)
                            if progress_cb:
                                progress_cb(idx, len(items), summary)
                            continue

                        taken_dt, date_source = resolve_taken_datetime(
                            local_file=staged_path,
                            media_type=item.media_type,
                            remote_mtime=item.mtime,
                        )
                        year_folder = f"{taken_dt.year}年"
                        month_folder = f"{taken_dt.month:02d}月"
                        dest_dir = self.backup_root / year_folder / month_folder
                        dest_dir.mkdir(parents=True, exist_ok=True)

                        final_path = pick_non_colliding_path(dest_dir, item.name)
                        shutil.move(str(staged_path), str(final_path))

                        try:
                            ts = taken_dt.timestamp()
                            os.utime(final_path, (ts, ts))
                        except Exception:
                            pass

                        shutil.rmtree(item_stage_dir, ignore_errors=True)

                        dest_rel = str(final_path.relative_to(self.backup_root)).replace("\\", "/")
                        note = f"時間依據：{date_source}"
                        if final_path.name != item.name:
                            note += f"；因同月有同名異檔，已自動更名為 {final_path.name}"

                        record = BackupRecordItem(
                            backup_time=now_str,
                            media_type=item.media_type,
                            original_name=item.name,
                            taken_date=taken_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            dest_folder=f"{year_folder}/{month_folder}",
                            dest_filename=final_path.name,
                            file_size_bytes=actual_size,
                            status="新增備份",
                            note=note,
                            device_id=device.device_id,
                            source_rel_path=item.rel_path,
                            file_hash=file_hash,
                            dest_rel_path=dest_rel,
                        )
                        self.ledger.record_success(record)
                        summary.records.append(record)

                        if item.media_type == "照片":
                            summary.copied_photos += 1
                        else:
                            summary.copied_videos += 1

                        emit_log(
                            f"[{idx}/{len(items)}] 已備份{item.media_type}：{item.name} → {year_folder}/{month_folder}/{final_path.name}"
                        )
                    except InterruptedError:
                        summary.cancelled = True
                        shutil.rmtree(item_stage_dir, ignore_errors=True)
                        emit_log("備份已由使用者安全中止。")
                        break
                    except Exception as exc:
                        summary.failed_count += 1
                        shutil.rmtree(item_stage_dir, ignore_errors=True)
                        err_text = f"複製失敗：{exc}"
                        summary.records.append(
                            BackupRecordItem(
                                backup_time=now_str,
                                media_type=item.media_type,
                                original_name=item.name,
                                taken_date="未知",
                                dest_folder="",
                                dest_filename="",
                                file_size_bytes=item.size_bytes,
                                status="失敗",
                                note=err_text,
                                device_id=device.device_id,
                                source_rel_path=item.rel_path,
                            )
                        )
                        emit_log(f"[{idx}/{len(items)}] ⚠ {item.name} {err_text}")

                    if progress_cb:
                        progress_cb(idx, len(items), summary)

        summary.session_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if self.write_csv or self.write_txt:
            self.ledger.export_reports(
                summary=summary,
                write_csv=self.write_csv,
                write_txt=self.write_txt,
            )
            if summary.csv_report_path:
                emit_log(f"已產生中文明細報表：{summary.csv_report_path}")
            if summary.txt_report_path:
                emit_log(f"已產生文字備份摘要：{summary.txt_report_path}")

        emit_log(
            f"本次任務結束：新增照片 {summary.copied_photos} 張、新增影片 {summary.copied_videos} 部、"
            f"跳過重複 {summary.skipped_duplicates} 個、失敗 {summary.failed_count} 個。"
        )
        return summary


# ==============================================================================
# 歸檔器乙：谷歌雲端硬碟網頁直傳省空間引擎（單檔接力上傳、傳完立即釋放暫存！）
# ==============================================================================

class GoogleDriveDirectOrganizer:
    """
    專為「電腦硬碟空間不夠」設計的單檔直傳歸檔器：
    1. 每次只從手機暫存「正在上傳的那一個檔案」，傳上谷歌雲端硬碟後立刻清除系統暫存。
    2. 電腦只保留極小的 SQLite 防重紀錄檔，下次插手機依然秒速跳過已傳過的檔案。
    3. 備份完成後，自動把中文明細報表與純文字摘要直接上傳至谷歌雲端硬碟的「備份明細報表」資料夾。
    """

    def __init__(
        self,
        drive_client,
        root_folder_name: str,
        ledger_db_path: Path,
        account_email: str = "",
        write_csv: bool = True,
        write_txt: bool = True,
    ) -> None:
        self.drive_client = drive_client
        self.root_folder_name = root_folder_name.strip() or "蘋果手機照片備份"
        self.account_email = account_email
        self.write_csv = write_csv
        self.write_txt = write_txt
        self.ledger = BackupLedger(
            db_path=ledger_db_path,
            verify_local_exists=False,  # 照片已存於雲端，本機不保留實體檔案
        )

    def run_backup(
        self,
        device: DetectedDevice,
        cancel_event: Optional[threading.Event] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        progress_cb: Optional[Callable[[int, int, BackupSessionSummary], None]] = None,
    ) -> BackupSessionSummary:
        dest_desc = f"谷歌雲端硬碟/{self.root_folder_name}"
        if self.account_email:
            dest_desc += f"（帳號：{self.account_email}）"

        summary = BackupSessionSummary(
            session_start=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            device_name=device.device_name,
            engine_name=device.engine_label,
            destination_label="谷歌雲端硬碟（網頁直傳省空間模式）",
            backup_root=dest_desc,
        )

        def emit_log(msg: str) -> None:
            if log_cb:
                log_cb(msg)

        emit_log(f"開始連線裝置：{device.device_name}（使用：{device.engine_label}）")
        emit_log(f"雲端目的地：{dest_desc}")
        emit_log("已啟用「單檔接力直傳省空間模式」：每個檔案上傳成功後立即釋放暫存空間！")

        self.drive_client.reset_session_cache()
        root_id = self.drive_client.ensure_folder(self.root_folder_name, "root")
        summary.cloud_root_url = self.drive_client.get_folder_web_url(root_id)

        with DeviceManager.open_session(device) as session:
            emit_log("正在掃描照片與影片清單，請保持手機螢幕解鎖與連線穩定…")
            items = session.list_media(cancel_event=cancel_event, progress_cb=emit_log)
            summary.total_scanned = len(items)
            emit_log(f"掃描完成，共找到 {len(items)} 個照片與影片檔案。")

            if progress_cb:
                progress_cb(0, len(items), summary)

            with tempfile.TemporaryDirectory(prefix="iphone_gdrive_stage_") as tmp_root_str:
                tmp_root = Path(tmp_root_str)

                for idx, item in enumerate(items, start=1):
                    if cancel_event and cancel_event.is_set():
                        summary.cancelled = True
                        emit_log("收到停止指令，已安全中止後續上傳（先前已上傳的檔案均已安全存於雲端）。")
                        break

                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    # 第一道防重：先查極小本機防重庫，已上傳過就不必從手機抓檔也不耗網路！
                    existing_rel = self.ledger.is_already_backed_up_fast(
                        device_id=device.device_id,
                        original_name=item.name,
                        file_size=item.size_bytes,
                        source_rel_path=item.rel_path,
                    )
                    if existing_rel:
                        summary.skipped_duplicates += 1
                        summary.records.append(
                            BackupRecordItem(
                                backup_time=now_str,
                                media_type=item.media_type,
                                original_name=item.name,
                                taken_date="（沿用雲端歷史紀錄）",
                                dest_folder=str(Path(existing_rel).parent).replace("\\", "/"),
                                dest_filename=Path(existing_rel).name,
                                file_size_bytes=item.size_bytes,
                                status="重複跳過",
                                note="防重紀錄顯示已上傳至谷歌雲端硬碟，直接跳過",
                                device_id=device.device_id,
                                source_rel_path=item.rel_path,
                                dest_rel_path=existing_rel,
                            )
                        )
                        if progress_cb:
                            progress_cb(idx, len(items), summary)
                        continue

                    item_stage_dir = tmp_root / f"item_{idx}"
                    try:
                        staged_path = session.pull_to_staging(
                            item=item,
                            staging_dir=item_stage_dir,
                            cancel_event=cancel_event,
                        )
                        actual_size = staged_path.stat().st_size

                        file_hash = compute_sha256(staged_path, cancel_event=cancel_event)
                        dup_rel = self.ledger.find_by_hash(file_hash)
                        if dup_rel:
                            summary.skipped_duplicates += 1
                            summary.records.append(
                                BackupRecordItem(
                                    backup_time=now_str,
                                    media_type=item.media_type,
                                    original_name=item.name,
                                    taken_date="（沿用雲端歷史紀錄）",
                                    dest_folder=str(Path(dup_rel).parent).replace("\\", "/"),
                                    dest_filename=Path(dup_rel).name,
                                    file_size_bytes=actual_size,
                                    status="重複跳過",
                                    note="內容指紋與雲端既有檔案完全相同，直接跳過",
                                    device_id=device.device_id,
                                    source_rel_path=item.rel_path,
                                    file_hash=file_hash,
                                    dest_rel_path=dup_rel,
                                )
                            )
                            if progress_cb:
                                progress_cb(idx, len(items), summary)
                            continue

                        taken_dt, date_source = resolve_taken_datetime(
                            local_file=staged_path,
                            media_type=item.media_type,
                            remote_mtime=item.mtime,
                        )
                        year_folder = f"{taken_dt.year}年"
                        month_folder = f"{taken_dt.month:02d}月"

                        _, month_folder_id = self.drive_client.ensure_year_month_folder(
                            root_folder_name=self.root_folder_name,
                            year_folder=year_folder,
                            month_folder=month_folder,
                        )
                        cloud_filename = self.drive_client.pick_non_colliding_cloud_name(
                            folder_id=month_folder_id,
                            filename=item.name,
                        )

                        cloud_file_id = self.drive_client.upload_file(
                            local_path=staged_path,
                            parent_folder_id=month_folder_id,
                            cloud_filename=cloud_filename,
                            cancel_event=cancel_event,
                        )

                        dest_rel = f"{year_folder}/{month_folder}/{cloud_filename}"
                        note = f"已直傳雲端（時間依據：{date_source}）"
                        if cloud_filename != item.name:
                            note += f"；因同月有同名異檔，雲端已自動更名為 {cloud_filename}"

                        record = BackupRecordItem(
                            backup_time=now_str,
                            media_type=item.media_type,
                            original_name=item.name,
                            taken_date=taken_dt.strftime("%Y-%m-%d %H:%M:%S"),
                            dest_folder=f"{year_folder}/{month_folder}",
                            dest_filename=cloud_filename,
                            file_size_bytes=actual_size,
                            status="新增備份",
                            note=note,
                            device_id=device.device_id,
                            source_rel_path=item.rel_path,
                            file_hash=file_hash,
                            dest_rel_path=dest_rel,
                            cloud_file_id=cloud_file_id,
                        )
                        self.ledger.record_success(record)
                        summary.records.append(record)

                        if item.media_type == "照片":
                            summary.copied_photos += 1
                        else:
                            summary.copied_videos += 1

                        emit_log(
                            f"[{idx}/{len(items)}] 已直傳雲端{item.media_type}：{item.name} → 雲端/{year_folder}/{month_folder}/{cloud_filename}"
                        )
                    except InterruptedError:
                        summary.cancelled = True
                        emit_log("雲端備份已由使用者安全中止。")
                        break
                    except Exception as exc:
                        summary.failed_count += 1
                        err_text = f"雲端上傳失敗：{exc}"
                        summary.records.append(
                            BackupRecordItem(
                                backup_time=now_str,
                                media_type=item.media_type,
                                original_name=item.name,
                                taken_date="未知",
                                dest_folder="",
                                dest_filename="",
                                file_size_bytes=item.size_bytes,
                                status="失敗",
                                note=err_text,
                                device_id=device.device_id,
                                source_rel_path=item.rel_path,
                            )
                        )
                        emit_log(f"[{idx}/{len(items)}] ⚠ {item.name} {err_text}")
                    finally:
                        # 關鍵：不論成功、跳過或失敗，立刻釋放單一檔案暫存空間，絕不累積硬碟佔用！
                        shutil.rmtree(item_stage_dir, ignore_errors=True)

                    if progress_cb:
                        progress_cb(idx, len(items), summary)

                # 產生中文明細報表並直接上傳至谷歌雲端硬碟「備份明細報表」資料夾
                summary.session_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if self.write_csv or self.write_txt:
                    report_stage_dir = tmp_root / "reports"
                    try:
                        csv_path, txt_path = self.ledger.export_reports_to_dir(
                            summary=summary,
                            report_dir=report_stage_dir,
                            write_csv=self.write_csv,
                            write_txt=self.write_txt,
                        )
                        _, report_folder_id = self.drive_client.ensure_report_folder(self.root_folder_name)
                        summary.cloud_report_folder_url = self.drive_client.get_folder_web_url(report_folder_id)

                        if csv_path and csv_path.exists():
                            self.drive_client.upload_file(
                                local_path=csv_path,
                                parent_folder_id=report_folder_id,
                                cloud_filename=csv_path.name,
                                mime_type="text/csv",
                            )
                            emit_log(f"已將中文明細報表上傳至谷歌雲端：{self.root_folder_name}/備份明細報表/{csv_path.name}")
                        if txt_path and txt_path.exists():
                            self.drive_client.upload_file(
                                local_path=txt_path,
                                parent_folder_id=report_folder_id,
                                cloud_filename=txt_path.name,
                                mime_type="text/plain",
                            )
                            emit_log(f"已將文字摘要報表上傳至谷歌雲端：{self.root_folder_name}/備份明細報表/{txt_path.name}")
                    except Exception as exc:
                        emit_log(f"⚠ 上傳中文明細報表至雲端時發生錯誤：{exc}")
                    finally:
                        shutil.rmtree(report_stage_dir, ignore_errors=True)

        emit_log(
            f"本次雲端備份任務結束：新增照片 {summary.copied_photos} 張、新增影片 {summary.copied_videos} 部、"
            f"跳過重複 {summary.skipped_duplicates} 個、失敗 {summary.failed_count} 個。"
        )
        return summary
