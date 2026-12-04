import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.database import Database
from app.scanner import DuplicateGroup, ScanResult, ScannedFile, SimilarGroup


def scanned_file(
    tmp_path: Path,
    name: str,
    *,
    changed_ns: int = 1,
    sha256: str | None = None,
    perceptual_hash: str | None = None,
    size_bytes: int = 123,
) -> ScannedFile:
    return ScannedFile(
        path=name,
        size_bytes=size_bytes,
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
        perceptual_hash=perceptual_hash,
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
            CREATE TABLE duplicate_groups (
                id INTEGER PRIMARY KEY,
                scan_id INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO duplicate_groups (id, scan_id, size_bytes, sha256)
            VALUES (1, 1, 123, 'legacy-hash')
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
            ) VALUES
                (1, 'photo.jpg', '2024-01-01', 1, 1, 1, 'JPEG', 4, 3),
                (1, 'photo-copy.jpg', '2024-01-01', 1, 1, 1, 'JPEG', 4, 3)
            """
        )
        connection.execute(
            """
            CREATE TABLE photo_file_catalog (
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
                sha256 TEXT,
                last_seen_scan_id INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO photo_file_catalog (
                path, size_bytes, modified_at, modified_ns, changed_ns,
                device, inode, image_format, width, height, sha256,
                last_seen_scan_id
            )
            VALUES (
                'cached.jpg', 10, '2024-01-01', 1, 1, 1, 1, 'JPEG', 4, 3,
                'cached-hash', 1
            )
            """
        )

    Database(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(duplicate_files)")
        }
        group_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(duplicate_groups)")
        }
        catalog_columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(photo_file_catalog)"
            )
        }
        scan_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(scans)")
        }
        scan = connection.execute(
            "SELECT files_reused FROM scans"
        ).fetchone()
        group = connection.execute(
            "SELECT match_type, similarity FROM duplicate_groups"
        ).fetchone()
        row = connection.execute(
            """
            SELECT capture_date, keywords_json, latitude, longitude
            FROM duplicate_files
            """
        ).fetchone()

    assert {"capture_date", "keywords_json", "latitude", "longitude"} <= columns
    assert {"size_bytes", "sha256"} <= columns
    assert {"match_type", "similarity"} <= group_columns
    assert "perceptual_hash" in catalog_columns
    assert "files_reused" in scan_columns
    assert scan == (0,)
    assert group == ("identical", None)
    assert row == (None, "[]", None, None)
    cached_file = Database(database_path).file_catalog(tmp_path)["cached.jpg"]
    assert cached_file.sha256 == "cached-hash"
    assert cached_file.perceptual_hash is None
    legacy_database = Database(database_path)
    legacy_group = legacy_database.duplicate_groups(1)[0]
    legacy_file = legacy_database.duplicate_file(1, 1)
    assert legacy_group["sha256"] == "legacy-hash"
    assert legacy_file is not None
    assert legacy_file["size_bytes"] == 123
    assert legacy_file["sha256"] == "legacy-hash"


def test_duplicate_groups_persist_metadata_as_api_fields(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "config" / "test.sqlite3")
    database.initialize()
    scan = database.create_scan("2024-01-01T00:00:00+00:00")
    files = tuple(
        scanned_file(
            tmp_path,
            f"photo-{index}.jpg",
            sha256="test-hash",
            perceptual_hash="0123456789abcdef",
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
    assert cached_files["photo-1.jpg"].perceptual_hash == "0123456789abcdef"


def test_similar_groups_persist_scores_and_delete_all_pair_references(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "config" / "test.sqlite3")
    database.initialize()
    scan = database.create_scan("2024-01-01T00:00:00+00:00")
    first = scanned_file(
        tmp_path,
        "first.jpg",
        sha256="first-hash",
        perceptual_hash="0000000000000001",
    )
    second = scanned_file(
        tmp_path,
        "second.jpg",
        sha256="second-hash",
        perceptual_hash="0000000000000003",
        size_bytes=456,
    )
    third = scanned_file(
        tmp_path,
        "third.jpg",
        sha256="third-hash",
        perceptual_hash="0000000000000007",
        size_bytes=789,
    )
    database.complete_scan(
        scan["id"],
        ScanResult(
            files_scanned=3,
            files_hashed=3,
            candidate_files=3,
            duplicate_groups=(),
            issues=(),
            catalog_files=(first, second, third),
            similar_groups=tuple(
                SimilarGroup(
                    similarity=98.4 - index * 0.1,
                    files=(first, second if index % 2 == 0 else third),
                )
                for index in range(12)
            ),
        ),
        "2024-01-01T00:01:00+00:00",
    )

    queries: list[str] = []
    connect = database._connect

    @contextmanager
    def traced_connect():
        with connect() as connection:
            connection.set_trace_callback(queries.append)
            yield connection

    database._connect = traced_connect
    try:
        first_page, total_groups = database.similar_groups(
            scan["id"],
            75,
            limit=10,
            offset=0,
        )
    finally:
        database._connect = connect

    assert sum(
        query.lstrip().upper().startswith(("SELECT", "WITH")) for query in queries
    ) == 1
    assert total_groups == 12
    assert len(first_page) == 10
    assert first_page[0]["similarity"] == 98.4
    assert first_page[0]["files"][1]["size_bytes"] == 456
    assert "total_groups" not in first_page[0]["files"][0]

    second_page, second_page_total = database.similar_groups(
        scan["id"],
        75,
        limit=10,
        offset=10,
    )
    assert second_page_total == 12
    assert len(second_page) == 2
    assert second_page[0]["similarity"] == 97.4

    filtered_groups, filtered_total = database.similar_groups(
        scan["id"],
        98,
        limit=10,
        offset=0,
    )
    assert filtered_total == 5
    assert len(filtered_groups) == 5

    file_id = first_page[0]["files"][0]["id"]
    file_record = database.duplicate_file(scan["id"], file_id)
    assert file_record is not None
    assert file_record["sha256"] == "first-hash"
    assert file_record["size_bytes"] == 123

    assert database.mark_duplicate_file_deleted(
        scan["id"],
        file_id,
        "2024-01-01T00:02:00+00:00",
    )
    remaining_groups, remaining_total = database.similar_groups(
        scan["id"],
        75,
        limit=10,
        offset=0,
    )
    assert remaining_groups == []
    assert remaining_total == 0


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


def test_photo_root_identity_change_clears_all_scan_data(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "config" / "test.sqlite3"
    database = Database(database_path)
    database.initialize()
    assert not database.update_photo_root_identity(str(tmp_path), 1, 1)

    files = (
        scanned_file(tmp_path, "one.jpg", sha256="same-hash"),
        scanned_file(tmp_path, "two.jpg", sha256="same-hash"),
    )
    scan = database.create_scan("2024-01-01T00:00:00+00:00")
    database.complete_scan(
        scan["id"],
        ScanResult(
            files_scanned=2,
            files_hashed=2,
            candidate_files=2,
            duplicate_groups=(
                DuplicateGroup(
                    size_bytes=123,
                    sha256="same-hash",
                    files=files,
                ),
            ),
            issues=(),
            catalog_files=files,
            observed_paths=tuple(file.path for file in files),
        ),
        "2024-01-01T00:01:00+00:00",
    )

    assert database.update_photo_root_identity(str(tmp_path), 1, 2)
    with sqlite3.connect(database_path) as connection:
        row_counts = [
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "scans",
                "duplicate_groups",
                "duplicate_files",
                "scan_issues",
                "photo_file_catalog",
            )
        ]

    assert row_counts == [0] * 5
