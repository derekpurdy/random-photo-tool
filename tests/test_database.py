import sqlite3
from pathlib import Path

from app.database import Database
from app.scanner import DuplicateGroup, ScanResult, ScannedFile


def test_initialize_migrates_existing_duplicate_file_table(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "config" / "test.sqlite3"
    database_path.parent.mkdir()
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE duplicate_files (
                id INTEGER PRIMARY KEY,
                group_id INTEGER NOT NULL,
                path TEXT NOT NULL,
                modified_at TEXT NOT NULL,
                modified_ns INTEGER NOT NULL,
                device INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                image_format TEXT NOT NULL,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                deleted_at TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO duplicate_files (
                group_id, path, modified_at, modified_ns, device, inode,
                image_format, width, height
            ) VALUES (1, 'photo.jpg', '2024-01-01', 1, 1, 1, 'JPEG', 4, 3)
            """
        )

    Database(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(duplicate_files)")
        }
        row = connection.execute(
            """
            SELECT capture_date, keywords_json, latitude, longitude
            FROM duplicate_files
            """
        ).fetchone()

    assert {"capture_date", "keywords_json", "latitude", "longitude"} <= columns
    assert row == (None, "[]", None, None)


def test_duplicate_groups_persist_metadata_as_api_fields(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "config" / "test.sqlite3")
    database.initialize()
    scan = database.create_scan("2024-01-01T00:00:00+00:00")
    files = tuple(
        ScannedFile(
            path=f"photo-{index}.jpg",
            size_bytes=123,
            modified_at="2024-01-01T00:00:00+00:00",
            absolute_path=tmp_path / f"photo-{index}.jpg",
            device=1,
            inode=index,
            modified_ns=1,
            image_format="JPEG",
            width=4,
            height=3,
            capture_date="2024:01:01 00:00:00",
            keywords=("winter", "family"),
            latitude=45.5,
            longitude=-73.6,
        )
        for index in (1, 2)
    )
    result = ScanResult(
        files_scanned=2,
        files_hashed=2,
        candidate_files=2,
        duplicate_groups=(
            DuplicateGroup(size_bytes=123, sha256="test-hash", files=files),
        ),
        issues=(),
    )

    database.complete_scan(scan["id"], result, "2024-01-01T00:01:00+00:00")

    duplicate_file = database.duplicate_groups(scan["id"])[0]["files"][0]
    assert duplicate_file["capture_date"] == "2024:01:01 00:00:00"
    assert duplicate_file["keywords"] == ["winter", "family"]
    assert duplicate_file["latitude"] == 45.5
    assert duplicate_file["longitude"] == -73.6
