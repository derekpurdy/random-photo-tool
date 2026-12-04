from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.scanner import ScannedFile, ScanResult

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    files_scanned INTEGER NOT NULL DEFAULT 0,
                    files_hashed INTEGER NOT NULL DEFAULT 0,
                    files_reused INTEGER NOT NULL DEFAULT 0,
                    candidate_files INTEGER NOT NULL DEFAULT 0,
                    duplicate_groups INTEGER NOT NULL DEFAULT 0,
                    duplicate_files INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT
                );

                CREATE TABLE IF NOT EXISTS duplicate_groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    match_type TEXT NOT NULL DEFAULT 'identical',
                    similarity REAL
                );

                CREATE TABLE IF NOT EXISTS duplicate_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id INTEGER NOT NULL
                        REFERENCES duplicate_groups(id) ON DELETE CASCADE,
                    path TEXT NOT NULL,
                    modified_at TEXT NOT NULL,
                    modified_ns INTEGER NOT NULL,
                    device INTEGER NOT NULL,
                    inode INTEGER NOT NULL,
                    image_format TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT,
                    capture_date TEXT,
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    latitude REAL,
                    longitude REAL,
                    deleted_at TEXT
                );

                CREATE TABLE IF NOT EXISTS scan_issues (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
                    path TEXT NOT NULL,
                    message TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS photo_root_identity (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    path TEXT NOT NULL,
                    device INTEGER NOT NULL,
                    inode INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS photo_file_catalog (
                    path TEXT PRIMARY KEY,
                    size_bytes INTEGER NOT NULL,
                    modified_at TEXT NOT NULL,
                    modified_ns INTEGER NOT NULL,
                    changed_ns INTEGER NOT NULL,
                    device INTEGER NOT NULL,
                    inode INTEGER NOT NULL,
                    image_format TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    capture_date TEXT,
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    latitude REAL,
                    longitude REAL,
                    perceptual_hash TEXT,
                    sha256 TEXT,
                    last_seen_scan_id INTEGER NOT NULL
                        REFERENCES scans(id) ON DELETE CASCADE
                );
                """
            )
            scan_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(scans)")
            }
            if "files_reused" not in scan_columns:
                connection.execute(
                    """
                    ALTER TABLE scans
                    ADD COLUMN files_reused INTEGER NOT NULL DEFAULT 0
                    """
                )
            duplicate_group_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(duplicate_groups)"
                )
            }
            if "match_type" not in duplicate_group_columns:
                connection.execute(
                    """
                    ALTER TABLE duplicate_groups
                    ADD COLUMN match_type TEXT NOT NULL DEFAULT 'identical'
                    """
                )
            if "similarity" not in duplicate_group_columns:
                connection.execute(
                    "ALTER TABLE duplicate_groups ADD COLUMN similarity REAL"
                )
            duplicate_file_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(duplicate_files)"
                )
            }
            metadata_columns = (
                ("size_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("sha256", "TEXT"),
                ("capture_date", "TEXT"),
                ("keywords_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("latitude", "REAL"),
                ("longitude", "REAL"),
            )
            for name, column_type in metadata_columns:
                if name not in duplicate_file_columns:
                    connection.execute(
                        f"ALTER TABLE duplicate_files ADD COLUMN {name} {column_type}"
                    )
            catalog_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(photo_file_catalog)"
                )
            }
            if "perceptual_hash" not in catalog_columns:
                connection.execute(
                    "ALTER TABLE photo_file_catalog ADD COLUMN perceptual_hash TEXT"
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_duplicate_groups_scan_match_score
                ON duplicate_groups (scan_id, match_type, similarity)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_duplicate_files_group_deleted
                ON duplicate_files (group_id, deleted_at)
                """
            )

    def update_photo_root_identity(
        self,
        path: str,
        device: int,
        inode: int,
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT path, device, inode
                FROM photo_root_identity
                WHERE id = 1
                """
            ).fetchone()

            if row is None:
                connection.execute(
                    """
                    INSERT INTO photo_root_identity (id, path, device, inode)
                    VALUES (1, ?, ?, ?)
                    """,
                    (path, device, inode),
                )
                return False

            if (
                row["path"] == path
                and row["device"] == device
                and row["inode"] == inode
            ):
                return False

            logger.warning(
                "Photo root identity changed; clearing saved scan data for %s",
                path,
            )
            connection.execute("DELETE FROM duplicate_files")
            connection.execute("DELETE FROM duplicate_groups")
            connection.execute("DELETE FROM scan_issues")
            connection.execute("DELETE FROM photo_file_catalog")
            connection.execute("DELETE FROM scans")
            connection.execute(
                """
                UPDATE photo_root_identity
                SET path = ?, device = ?, inode = ?
                WHERE id = 1
                """,
                (path, device, inode),
            )
            return True

    def mark_running_scans_interrupted(self, completed_at: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE scans
                SET status = 'interrupted', phase = 'interrupted',
                    completed_at = ?, error_message = ?
                WHERE status = 'running'
                """,
                (completed_at, "The application restarted during this scan."),
            )

    def create_scan(self, started_at: str) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO scans (status, phase, started_at)
                VALUES ('running', 'starting', ?)
                """,
                (started_at,),
            )
            row = connection.execute(
                "SELECT * FROM scans WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return dict(row)

    def file_catalog(self, photo_root: Path) -> dict[str, ScannedFile]:
        root = photo_root.resolve()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM photo_file_catalog"
            ).fetchall()
        return {
            row["path"]: ScannedFile(
                path=row["path"],
                size_bytes=row["size_bytes"],
                modified_at=row["modified_at"],
                absolute_path=root / row["path"],
                device=row["device"],
                inode=row["inode"],
                modified_ns=row["modified_ns"],
                image_format=row["image_format"],
                width=row["width"],
                height=row["height"],
                capture_date=row["capture_date"],
                keywords=tuple(json.loads(row["keywords_json"])),
                latitude=row["latitude"],
                longitude=row["longitude"],
                perceptual_hash=row["perceptual_hash"],
                changed_ns=row["changed_ns"],
                sha256=row["sha256"],
            )
            for row in rows
        }

    def update_progress(
        self,
        scan_id: int,
        phase: str,
        files_scanned: int,
        files_hashed: int,
        files_reused: int,
        candidate_files: int,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE scans
                SET phase = ?, files_scanned = ?, files_hashed = ?,
                    files_reused = ?, candidate_files = ?
                WHERE id = ? AND status = 'running'
                """,
                (
                    phase,
                    files_scanned,
                    files_hashed,
                    files_reused,
                    candidate_files,
                    scan_id,
                ),
            )

    def complete_scan(
        self,
        scan_id: int,
        result: ScanResult,
        completed_at: str,
    ) -> None:
        duplicate_file_count = sum(
            len(group.files) - 1 for group in result.duplicate_groups
        )
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO photo_file_catalog (
                    path, size_bytes, modified_at, modified_ns, changed_ns,
                    device, inode, image_format, width, height, capture_date,
                    keywords_json, latitude, longitude, perceptual_hash, sha256,
                    last_seen_scan_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    modified_at = excluded.modified_at,
                    modified_ns = excluded.modified_ns,
                    changed_ns = excluded.changed_ns,
                    device = excluded.device,
                    inode = excluded.inode,
                    image_format = excluded.image_format,
                    width = excluded.width,
                    height = excluded.height,
                    capture_date = excluded.capture_date,
                    keywords_json = excluded.keywords_json,
                    latitude = excluded.latitude,
                    longitude = excluded.longitude,
                    perceptual_hash = excluded.perceptual_hash,
                    sha256 = excluded.sha256,
                    last_seen_scan_id = excluded.last_seen_scan_id
                """,
                [
                    (
                        file.path,
                        file.size_bytes,
                        file.modified_at,
                        file.modified_ns,
                        file.changed_ns,
                        file.device,
                        file.inode,
                        file.image_format,
                        file.width,
                        file.height,
                        file.capture_date,
                        json.dumps(file.keywords, ensure_ascii=False),
                        file.latitude,
                        file.longitude,
                        file.perceptual_hash,
                        file.sha256,
                        scan_id,
                    )
                    for file in result.catalog_files
                ],
            )
            if result.walk_complete:
                connection.execute(
                    "DELETE FROM photo_file_catalog WHERE last_seen_scan_id != ?",
                    (scan_id,),
                )
            elif result.observed_paths:
                connection.execute(
                    """
                    CREATE TEMP TABLE observed_photo_paths (
                        path TEXT PRIMARY KEY
                    )
                    """
                )
                connection.executemany(
                    "INSERT INTO observed_photo_paths (path) VALUES (?)",
                    [(path,) for path in result.observed_paths],
                )
                connection.execute(
                    """
                    DELETE FROM photo_file_catalog
                    WHERE path IN (SELECT path FROM observed_photo_paths)
                        AND last_seen_scan_id != ?
                    """,
                    (scan_id,),
                )

            for group in result.duplicate_groups:
                cursor = connection.execute(
                    """
                    INSERT INTO duplicate_groups (
                        scan_id, size_bytes, sha256, match_type
                    )
                    VALUES (?, ?, ?, 'identical')
                    """,
                    (scan_id, group.size_bytes, group.sha256),
                )
                connection.executemany(
                    """
                    INSERT INTO duplicate_files (
                        group_id, path, modified_at, modified_ns, device, inode,
                        image_format, width, height, size_bytes, sha256,
                        capture_date, keywords_json, latitude, longitude
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            cursor.lastrowid,
                            file.path,
                            file.modified_at,
                            file.modified_ns,
                            file.device,
                            file.inode,
                            file.image_format,
                            file.width,
                            file.height,
                            file.size_bytes,
                            file.sha256,
                            file.capture_date,
                            json.dumps(file.keywords, ensure_ascii=False),
                            file.latitude,
                            file.longitude,
                        )
                        for file in group.files
                    ],
                )

            for group in result.similar_groups:
                cursor = connection.execute(
                    """
                    INSERT INTO duplicate_groups (
                        scan_id, size_bytes, sha256, match_type, similarity
                    )
                    VALUES (?, 0, '', 'similar', ?)
                    """,
                    (scan_id, group.similarity),
                )
                connection.executemany(
                    """
                    INSERT INTO duplicate_files (
                        group_id, path, modified_at, modified_ns, device, inode,
                        image_format, width, height, size_bytes, sha256,
                        capture_date, keywords_json, latitude, longitude
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            cursor.lastrowid,
                            file.path,
                            file.modified_at,
                            file.modified_ns,
                            file.device,
                            file.inode,
                            file.image_format,
                            file.width,
                            file.height,
                            file.size_bytes,
                            file.sha256,
                            file.capture_date,
                            json.dumps(file.keywords, ensure_ascii=False),
                            file.latitude,
                            file.longitude,
                        )
                        for file in group.files
                    ],
                )

            connection.executemany(
                """
                INSERT INTO scan_issues (scan_id, path, message)
                VALUES (?, ?, ?)
                """,
                [
                    (scan_id, issue.path, issue.message)
                    for issue in result.issues
                ],
            )
            connection.execute(
                """
                UPDATE scans
                SET status = 'completed', phase = 'completed',
                    completed_at = ?, files_scanned = ?, files_hashed = ?,
                    files_reused = ?, candidate_files = ?, duplicate_groups = ?,
                    duplicate_files = ?, error_count = ?
                WHERE id = ?
                """,
                (
                    completed_at,
                    result.files_scanned,
                    result.files_hashed,
                    result.files_reused,
                    result.candidate_files,
                    len(result.duplicate_groups),
                    duplicate_file_count,
                    len(result.issues),
                    scan_id,
                ),
            )

    def fail_scan(
        self,
        scan_id: int,
        completed_at: str,
        error_message: str,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE scans
                SET status = 'failed', phase = 'failed',
                    completed_at = ?, error_message = ?
                WHERE id = ?
                """,
                (completed_at, error_message, scan_id),
            )

    def latest_scan(self) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row is not None else None

    def duplicate_groups(self, scan_id: int) -> list[dict[str, Any]]:
        with self._connect() as connection:
            groups = connection.execute(
                """
                SELECT groups.id, groups.size_bytes, groups.sha256
                FROM duplicate_groups AS groups
                JOIN duplicate_files AS files ON files.group_id = groups.id
                WHERE groups.scan_id = ? AND groups.match_type = 'identical'
                    AND files.deleted_at IS NULL
                GROUP BY groups.id
                HAVING COUNT(files.id) >= 2
                ORDER BY groups.size_bytes, groups.sha256
                """,
                (scan_id,),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for group in groups:
                files = connection.execute(
                    """
                    SELECT files.id, files.path, files.modified_at,
                        files.image_format, files.width, files.height,
                        files.size_bytes,
                        files.capture_date, files.keywords_json,
                        files.latitude, files.longitude,
                        groups.size_bytes
                    FROM duplicate_files AS files
                    JOIN duplicate_groups AS groups ON groups.id = files.group_id
                    WHERE files.group_id = ? AND files.deleted_at IS NULL
                    ORDER BY files.path
                    """,
                    (group["id"],),
                ).fetchall()
                file_results = []
                for file in files:
                    file_result = dict(file)
                    file_result["keywords"] = json.loads(
                        file_result.pop("keywords_json")
                    )
                    file_results.append(file_result)
                results.append(
                    {
                        "size_bytes": group["size_bytes"],
                        "sha256": group["sha256"],
                        "files": file_results,
                    }
                )
        return results

    def similar_groups(
        self,
        scan_id: int,
        minimum_similarity: float,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], int]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                WITH matching_groups AS (
                    SELECT groups.id, groups.similarity
                    FROM duplicate_groups AS groups
                    JOIN duplicate_files AS files
                        ON files.group_id = groups.id
                    WHERE groups.scan_id = ?
                        AND groups.match_type = 'similar'
                        AND groups.similarity >= ?
                        AND files.deleted_at IS NULL
                    GROUP BY groups.id, groups.similarity
                    HAVING COUNT(files.id) >= 2
                ),
                total_groups AS (
                    SELECT COUNT(*) AS total FROM matching_groups
                ),
                paged_groups AS (
                    SELECT id, similarity
                    FROM matching_groups
                    ORDER BY similarity DESC, id
                    LIMIT ? OFFSET ?
                )
                SELECT total_groups.total AS total_groups,
                    paged_groups.id AS group_id, paged_groups.similarity,
                    files.id, files.path, files.size_bytes,
                    files.modified_at, files.image_format, files.width,
                    files.height, files.capture_date, files.keywords_json,
                    files.latitude, files.longitude
                FROM total_groups
                LEFT JOIN paged_groups ON 1 = 1
                LEFT JOIN duplicate_files AS files
                    ON files.group_id = paged_groups.id
                    AND files.deleted_at IS NULL
                ORDER BY paged_groups.similarity DESC,
                    paged_groups.id, files.path
                """,
                (scan_id, minimum_similarity, limit, offset),
            ).fetchall()

        results: list[dict[str, Any]] = []
        total_groups = int(rows[0]["total_groups"]) if rows else 0
        current_group_id: int | None = None
        current_similarity: float | None = None
        current_files: list[dict[str, Any]] = []
        for row in rows:
            if row["group_id"] is None:
                continue
            if row["group_id"] != current_group_id:
                if current_group_id is not None and len(current_files) >= 2:
                    results.append(
                        {
                            "similarity": current_similarity,
                            "files": current_files,
                        }
                    )
                current_group_id = row["group_id"]
                current_similarity = row["similarity"]
                current_files = []

            file_result = dict(row)
            file_result.pop("total_groups")
            file_result.pop("group_id")
            file_result.pop("similarity")
            file_result["keywords"] = json.loads(
                file_result.pop("keywords_json")
            )
            current_files.append(file_result)

        if current_group_id is not None and len(current_files) >= 2:
            results.append(
                {
                    "similarity": current_similarity,
                    "files": current_files,
                }
            )
        return results, total_groups

    def duplicate_file(self, scan_id: int, file_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT files.*, groups.scan_id, groups.match_type,
                    groups.size_bytes AS group_size_bytes,
                    groups.sha256 AS group_sha256
                FROM duplicate_files AS files
                JOIN duplicate_groups AS groups ON groups.id = files.group_id
                JOIN scans ON scans.id = groups.scan_id
                WHERE groups.scan_id = ?
                    AND files.id = ?
                    AND files.deleted_at IS NULL
                    AND scans.status = 'completed'
                    AND (
                        SELECT COUNT(*)
                        FROM duplicate_files AS active_files
                        WHERE active_files.group_id = groups.id
                            AND active_files.deleted_at IS NULL
                    ) >= 2
                """,
                (scan_id, file_id),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        if record["match_type"] != "similar":
            record["size_bytes"] = record["group_size_bytes"]
        record["sha256"] = record["sha256"] or record["group_sha256"]
        return record

    def mark_duplicate_file_deleted(
        self,
        scan_id: int,
        file_id: int,
        deleted_at: str,
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT files.path
                FROM duplicate_files AS files
                JOIN duplicate_groups AS groups ON groups.id = files.group_id
                WHERE files.id = ? AND groups.scan_id = ?
                    AND files.deleted_at IS NULL
                """,
                (file_id, scan_id),
            ).fetchone()
            if row is None:
                return False
            cursor = connection.execute(
                """
                UPDATE duplicate_files
                SET deleted_at = ?
                WHERE path = ?
                    AND deleted_at IS NULL
                    AND group_id IN (
                        SELECT id FROM duplicate_groups WHERE scan_id = ?
                    )
                """,
                (deleted_at, row["path"], scan_id),
            )
            if cursor.rowcount == 0:
                return False

            counts = connection.execute(
                """
                SELECT COUNT(*) AS group_count,
                    COALESCE(SUM(file_count - 1), 0) AS file_count
                FROM (
                    SELECT groups.id, COUNT(files.id) AS file_count
                    FROM duplicate_groups AS groups
                    JOIN duplicate_files AS files
                        ON files.group_id = groups.id
                    WHERE groups.scan_id = ?
                        AND groups.match_type = 'identical'
                        AND files.deleted_at IS NULL
                    GROUP BY groups.id
                    HAVING COUNT(files.id) >= 2
                )
                """,
                (scan_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE scans
                SET duplicate_groups = ?, duplicate_files = ?
                WHERE id = ?
                """,
                (counts["group_count"], counts["file_count"], scan_id),
            )
        return True

    def scan_issues(self, scan_id: int) -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT path, message
                FROM scan_issues
                WHERE scan_id = ?
                ORDER BY path
                """,
                (scan_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
