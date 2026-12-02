import sqlite3
from pathlib import Path

from app.database import Database
from app.scanner import DuplicateGroup, ScanResult, ScannedFile


def scanned_file(
    tmp_path: Path,
    name: str,
    *,
    changed_ns: int = 1,
    sha256: str | None = None,
) -> ScannedFile:
    return ScannedFile(
        path=name,
        size_bytes=123,
        modified_at="2024-01-01T00:00:00+00:00",
        absolute_path=tmp_path / name,
        device=1,
        inode=1,
        modified_ns=1,
        image_format="JPEG",
        width=4,
        height=3,
        capture_date="2024:01:01 00:00:00",
        keywords=("winter", "family"),
        latitude=45.5,
        longitude=-73.6,
        changed_ns=changed_ns,
        sha256=sha256,
    )


def test_initialize_migrates_existing_duplicate_file_table(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "config" / "test.sqlite3"
    database_path.parent.mkdir()
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE scans (
                id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                phase TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                files_scanned INTEGER NOT NULL DEFAULT 0,
                files_hashed INTEGER NOT NULL DEFAULT 0,
                candidate_files INTEGER NOT NULL DEFAULT 0,
                duplicate_groups INTEGER NOT NULL DEFAULT 0,
                duplicate_files INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO scans (status, phase, started_at)
            VALUES ('completed', 'completed', '2024-01-01T00:00:00+00:00')
            """
        )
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
        scan_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(scans)")
        }
        scan = connection.execute(
            "SELECT files_reused FROM scans"
        ).fetchone()
        row = connection.execute(
            """
            SELECT capture_date, keywords_json, latitude, longitude
            FROM duplicate_files
            """
        ).fetchone()

    assert {"capture_date", "keywords_json", "latitude", "longitude"} <= columns
    assert "files_reused" in scan_columns
    assert scan == (0,)
    assert row == (None, "[]", None, None)


def test_duplicate_groups_persist_metadata_as_api_fields(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "config" / "test.sqlite3")
    database.initialize()
    scan = database.create_scan("2024-01-01T00:00:00+00:00")
    files = tuple(
        scanned_file(tmp_path, f"photo-{index}.jpg", sha256="test-hash")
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
        catalog_files=files,
        observed_paths=tuple(file.path for file in files),
    )

    database.complete_scan(scan["id"], result, "2024-01-01T00:01:00+00:00")

    duplicate_file = database.duplicate_groups(scan["id"])[0]["files"][0]
    assert duplicate_file["capture_date"] == "2024:01:01 00:00:00"
    assert duplicate_file["keywords"] == ["winter", "family"]
    assert duplicate_file["latitude"] == 45.5
    assert duplicate_file["longitude"] == -73.6

    cached_files = database.file_catalog(tmp_path)
    assert set(cached_files) == {"photo-1.jpg", "photo-2.jpg"}
    assert cached_files["photo-1.jpg"].sha256 == "test-hash"
    assert cached_files["photo-1.jpg"].changed_ns == 1


def test_incomplete_walk_preserves_unobserved_catalog_entries(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "config" / "test.sqlite3")
    database.initialize()
    database.update_photo_root_identity(str(tmp_path), 1, 1)

    first_scan = database.create_scan("2024-01-01T00:00:00+00:00")
    first_file = scanned_file(tmp_path, "kept.jpg", sha256="old-hash")
    database.complete_scan(
        first_scan["id"],
        ScanResult(
            files_scanned=1,
            files_hashed=0,
            candidate_files=0,
            duplicate_groups=(),
            issues=(),
            catalog_files=(first_file,),
            observed_paths=("kept.jpg",),
            walk_complete=True,
        ),
        "2024-01-01T00:01:00+00:00",
    )

    second_scan = database.create_scan("2024-01-02T00:00:00+00:00")
    new_file = scanned_file(tmp_path, "new.jpg")
    database.complete_scan(
        second_scan["id"],
        ScanResult(
            files_scanned=1,
            files_hashed=0,
            candidate_files=0,
            duplicate_groups=(),
            issues=(),
            catalog_files=(new_file,),
            observed_paths=("new.jpg",),
            walk_complete=False,
        ),
        "2024-01-02T00:01:00+00:00",
    )

    assert set(database.file_catalog(tmp_path)) == {"kept.jpg", "new.jpg"}

    third_scan = database.create_scan("2024-01-03T00:00:00+00:00")
    database.complete_scan(
        third_scan["id"],
        ScanResult(
            files_scanned=1,
            files_hashed=0,
            candidate_files=0,
            duplicate_groups=(),
            issues=(),
            catalog_files=(new_file,),
            observed_paths=("new.jpg",),
            walk_complete=True,
        ),
        "2024-01-03T00:01:00+00:00",
    )

    assert set(database.file_catalog(tmp_path)) == {"new.jpg"}

    database.update_photo_root_identity(str(tmp_path), 2, 2)
    assert database.file_catalog(tmp_path) == {}
