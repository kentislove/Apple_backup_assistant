# -*- coding: utf-8 -*-
"""
備份紀錄資料庫與中文明細報表模組（第二版：同時支援本機與谷歌雲端直連模式）

功能：
1. 本機模式／谷歌官方虛擬磁碟機模式：資料庫放在備份資料夾內，並驗證目標檔是否仍存在。
2. 谷歌雲端直連模式：電腦裡只留一個極小的歷史防重資料庫（位於程式目錄下的「雲端防重紀錄」），
   每筆紀錄同時記錄雲端檔案編號（cloud_file_id），掃描飛快且幾乎不佔硬碟空間；
   明細報表則於系統暫存產生後直接上傳到谷歌雲端硬碟的「備份明細報表」資料夾。
"""

import csv
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional, Tuple


@dataclass
class BackupRecordItem:
    """單一檔案的備份執行結果紀錄。"""

    backup_time: str
    media_type: str  # 「照片」或「影片」
    original_name: str
    taken_date: str
    dest_folder: str
    dest_filename: str
    file_size_bytes: int
    status: str  # 「新增備份」、「重複跳過」、「失敗」
    note: str = ""
    device_id: str = ""
    source_rel_path: str = ""
    file_hash: str = ""
    dest_rel_path: str = ""
    cloud_file_id: str = ""


@dataclass
class BackupSessionSummary:
    """整次備份任務的彙總統計。"""

    session_start: str
    session_end: str = ""
    device_name: str = ""
    engine_name: str = ""
    destination_label: str = ""
    backup_root: str = ""
    total_scanned: int = 0
    copied_photos: int = 0
    copied_videos: int = 0
    skipped_duplicates: int = 0
    failed_count: int = 0
    cancelled: bool = False
    records: List[BackupRecordItem] = field(default_factory=list)
    csv_report_path: Optional[str] = None
    txt_report_path: Optional[str] = None
    cloud_root_url: Optional[str] = None
    cloud_report_folder_url: Optional[str] = None


class BackupLedger:
    """管理備份歷史防重資料庫與中文報表匯出。"""

    DB_FILENAME = "備份紀錄資料庫.db"
    REPORT_DIRNAME = "備份明細報表"

    def __init__(
        self,
        backup_root: Optional[Path] = None,
        db_path: Optional[Path] = None,
        verify_local_exists: bool = True,
    ) -> None:
        self.verify_local_exists = verify_local_exists
        if db_path is not None:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.backup_root = Path(backup_root) if backup_root else self.db_path.parent
        else:
            if backup_root is None:
                raise ValueError("必須指定 backup_root 或 db_path")
            self.backup_root = Path(backup_root)
            self.backup_root.mkdir(parents=True, exist_ok=True)
            self.db_path = self.backup_root / self.DB_FILENAME
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS backed_up_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    source_rel_path TEXT NOT NULL,
                    original_name TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    file_hash TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    taken_date TEXT NOT NULL,
                    dest_rel_path TEXT NOT NULL,
                    backup_time TEXT NOT NULL,
                    cloud_file_id TEXT DEFAULT ''
                )
                """
            )
            # 相容舊版資料表自動補欄位
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(backed_up_files)").fetchall()}
            if "cloud_file_id" not in cols:
                conn.execute("ALTER TABLE backed_up_files ADD COLUMN cloud_file_id TEXT DEFAULT ''")

            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_device_name_size
                ON backed_up_files (device_id, original_name, file_size)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_file_hash
                ON backed_up_files (file_hash)
                """
            )
            conn.commit()

    def _is_entry_valid(self, dest_rel: str) -> bool:
        if not self.verify_local_exists:
            return True
        return (self.backup_root / dest_rel).exists()

    def is_already_backed_up_fast(
        self,
        device_id: str,
        original_name: str,
        file_size: int,
        source_rel_path: str = "",
    ) -> Optional[str]:
        """快速預檢：在從手機下載檔案之前先查資料庫，已備份過直接跳過！"""
        with self._connect() as conn:
            if file_size > 0:
                row = conn.execute(
                    """
                    SELECT dest_rel_path FROM backed_up_files
                    WHERE device_id = ? AND original_name = ? AND file_size = ?
                    LIMIT 1
                    """,
                    (device_id, original_name, file_size),
                ).fetchone()
            elif source_rel_path:
                row = conn.execute(
                    """
                    SELECT dest_rel_path FROM backed_up_files
                    WHERE device_id = ? AND source_rel_path = ? AND original_name = ?
                    LIMIT 1
                    """,
                    (device_id, source_rel_path, original_name),
                ).fetchone()
            else:
                return None

        if row:
            dest_rel = row["dest_rel_path"]
            if self._is_entry_valid(dest_rel):
                return dest_rel
        return None

    def find_by_hash(self, file_hash: str) -> Optional[str]:
        """依檔案內容指紋檢查是否已存在完全相同的檔案。"""
        if not file_hash:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT dest_rel_path FROM backed_up_files
                WHERE file_hash = ?
                LIMIT 1
                """,
                (file_hash,),
            ).fetchone()
        if row:
            dest_rel = row["dest_rel_path"]
            if self._is_entry_valid(dest_rel):
                return dest_rel
        return None

    def record_success(self, item: BackupRecordItem) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO backed_up_files (
                    device_id, source_rel_path, original_name, file_size,
                    file_hash, media_type, taken_date, dest_rel_path, backup_time, cloud_file_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.device_id,
                    item.source_rel_path,
                    item.original_name,
                    item.file_size_bytes,
                    item.file_hash,
                    item.media_type,
                    item.taken_date,
                    item.dest_rel_path,
                    item.backup_time,
                    item.cloud_file_id,
                ),
            )
            conn.commit()

    def get_total_recorded_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM backed_up_files").fetchone()
            return int(row["cnt"]) if row else 0

    def export_reports_to_dir(
        self,
        summary: BackupSessionSummary,
        report_dir: Path,
        write_csv: bool = True,
        write_txt: bool = True,
    ) -> Tuple[Optional[Path], Optional[Path]]:
        """將繁體中文明細報表寫入指定資料夾，並回傳產生的檔案路徑。"""
        report_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path: Optional[Path] = None
        txt_path: Optional[Path] = None

        if write_csv:
            csv_path = report_dir / f"備份明細_{stamp}.csv"
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(
                    [
                        "備份時間",
                        "媒體類型",
                        "原始檔名",
                        "拍攝日期",
                        "歸檔資料夾",
                        "儲存檔名",
                        "檔案大小(百萬位元組)",
                        "處理狀態",
                        "備註說明",
                    ]
                )
                for rec in summary.records:
                    size_mb = round(rec.file_size_bytes / (1024 * 1024), 2)
                    writer.writerow(
                        [
                            rec.backup_time,
                            rec.media_type,
                            rec.original_name,
                            rec.taken_date,
                            rec.dest_folder,
                            rec.dest_filename,
                            f"{size_mb:.2f}",
                            rec.status,
                            rec.note,
                        ]
                    )

        if write_txt:
            txt_path = report_dir / f"備份摘要_{stamp}.txt"
            status_text = "使用者手動中斷（已處理檔案均已安全保存）" if summary.cancelled else "全部完成"
            lines = [
                "==============================================",
                "      蘋果手機照片與影片自動備份明細摘要",
                "==============================================",
                f"備份狀態　：{status_text}",
                f"開始時間　：{summary.session_start}",
                f"結束時間　：{summary.session_end}",
                f"來源裝置　：{summary.device_name}",
                f"讀取方式　：{summary.engine_name}",
                f"儲存方式　：{summary.destination_label}",
                f"備份位置　：{summary.backup_root}",
                "----------------------------------------------",
                f"總掃描媒體數量：{summary.total_scanned} 個",
                f"本次新增照片數：{summary.copied_photos} 張",
                f"本次新增影片數：{summary.copied_videos} 部",
                f"已備份自動跳過：{summary.skipped_duplicates} 個",
                f"處理失敗數量　：{summary.failed_count} 個",
                "==============================================",
                "",
                "【備註】本工具全程採用「唯讀安全複製」，絕不刪除手機內任何原始檔案。",
            ]
            if summary.failed_count > 0:
                lines.append("")
                lines.append("【失敗清單】")
                for rec in summary.records:
                    if rec.status == "失敗":
                        lines.append(f"- {rec.original_name}：{rec.note}")
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))

        return csv_path, txt_path

    def export_reports(
        self,
        summary: BackupSessionSummary,
        write_csv: bool = True,
        write_txt: bool = True,
    ) -> None:
        report_dir = self.backup_root / self.REPORT_DIRNAME
        csv_path, txt_path = self.export_reports_to_dir(
            summary=summary,
            report_dir=report_dir,
            write_csv=write_csv,
            write_txt=write_txt,
        )
        summary.csv_report_path = str(csv_path) if csv_path else None
        summary.txt_report_path = str(txt_path) if txt_path else None
