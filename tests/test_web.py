import asyncio
import os
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, time as datetime_time
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.main import (
    DailyScanSchedule,
    ScanAlreadyRunningError,
    _parse_daily_scan_schedule,
    _parse_daily_scan_time,
    _run_daily_scans,
    create_app,
    scan_directory,
)
from app.scanner import DuplicateGroup, ScannedFile, SimilarGroup, ScanResult


def image_bytes(color: tuple[int, int, int] = (12, 34, 56)) -> bytes:
    output = BytesIO()
    Image.new("RGB", (8, 6), color=color).save(output, format="PNG")
    return output.getvalue()


def image_bytes_with_exif_metadata() -> bytes:
    exif = Image.Exif()
    exif[34665] = {36867: "2024:05:06 07:08:09"}
    exif[40094] = "family;beach".encode("utf-16le")
    exif[34853] = {
        1: "N",
        2: (12, 30, 0),
        3: "E",
        4: (45, 15, 30),
    }
    output = BytesIO()
    Image.new("RGB", (8, 6), color=(12, 34, 56)).save(
        output, format="JPEG", exif=exif
    )
    return output.getvalue()


def patterned_image_bytes(
    format: str = "PNG",
    brightness: float = 1.0,
    variant: bool = False,
) -> bytes:
    image = Image.new("RGB", (128, 96), color=(235, 230, 220))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 8, 84, 82), fill=(40, 100, 170))
    draw.ellipse((48, 20, 116, 88), fill=(205, 65, 50))
    draw.line((4, 90, 124, 5), fill=(35, 40, 45), width=4)
    if variant:
        draw.rectangle((0, 0, 20, 20), fill=(0, 0, 0))
    if brightness != 1.0:
        image = image.point(lambda value: int(value * brightness))
    output = BytesIO()
    options = {"quality": 90} if format == "JPEG" else {}
    image.save(output, format=format, **options)
    return output.getvalue()


def wait_for_scan(client: TestClient) -> dict[str, object]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        scan = client.get("/api/scans/latest").json()["scan"]
        if scan["status"] != "running":
            return scan
        time.sleep(0.01)
    raise AssertionError("Scan did not finish in time.")


def test_daily_scan_time_requires_zero_padded_24_hour_hh_mm() -> None:
    assert _parse_daily_scan_time("02:05") == datetime_time(2, 5)
    with pytest.raises(ValueError, match="HH:MM"):
        _parse_daily_scan_time("2:05")
    with pytest.raises(ValueError, match="HH:MM"):
        _parse_daily_scan_time("25:00")


def test_daily_scan_schedule_accepts_daily_and_weekly() -> None:
    assert _parse_daily_scan_schedule("@daily") is DailyScanSchedule.DAILY
    assert _parse_daily_scan_schedule("@weekly") is DailyScanSchedule.WEEKLY
    with pytest.raises(ValueError, match="@daily or @weekly"):
        _parse_daily_scan_schedule("@monthly")


def test_daily_scheduler_waits_for_current_scan_and_runs_at_next_time() -> None:
    current_time = datetime(2026, 12, 1, 1, 59)

    class FakeScanManager:
        calls = 0

        def start_scan(self) -> None:
            self.calls += 1
            if self.calls == 1:
                raise ScanAlreadyRunningError

    class StopScheduler(Exception):
        pass

    manager = FakeScanManager()
    sleeps = 0

    async def controlled_sleep(seconds: float) -> None:
        nonlocal current_time, sleeps
        sleeps += 1
        if sleeps <= 2:
            current_time += timedelta(seconds=seconds)
        else:
            raise StopScheduler

    with pytest.raises(StopScheduler):
        asyncio.run(
            _run_daily_scans(
                manager,
                datetime_time(2, 0),
                DailyScanSchedule.DAILY,
                now=lambda: current_time,
                sleep=controlled_sleep,
            )
        )

    assert manager.calls == 2
    assert current_time == datetime(2026, 12, 1, 2, 0, 1)


def test_weekly_scheduler_runs_sunday_at_configured_time() -> None:
    current_time = datetime(2026, 12, 7, 12, 0)

    class FakeScanManager:
        calls = 0

        def start_scan(self) -> None:
            self.calls += 1

    class StopScheduler(Exception):
        pass

    manager = FakeScanManager()
    sleeps = 0

    async def controlled_sleep(seconds: float) -> None:
        nonlocal current_time, sleeps
        sleeps += 1
        if sleeps == 1:
            current_time += timedelta(seconds=seconds)
        else:
            raise StopScheduler

    with pytest.raises(StopScheduler):
        asyncio.run(
            _run_daily_scans(
                manager,
                datetime_time(14, 0),
                DailyScanSchedule.WEEKLY,
                now=lambda: current_time,
                sleep=controlled_sleep,
            )
        )

    assert manager.calls == 1
    assert current_time == datetime(2026, 12, 13, 14, 0)


def test_daily_scan_environment_starts_scheduler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    monkeypatch.setenv("AUTO_SCAN_ENABLED", "true")
    monkeypatch.setenv("AUTO_SCAN_TIME", "03:15")
    monkeypatch.setenv("AUTO_SCAN_SCHEDULE", "@weekly")
    scheduled_schedules: list[tuple[datetime_time, DailyScanSchedule]] = []

    async def fake_scheduler(
        _scan_manager: object,
        scheduled_time: datetime_time,
        schedule: DailyScanSchedule,
    ) -> None:
        scheduled_schedules.append((scheduled_time, schedule))
        await asyncio.Event().wait()

    monkeypatch.setattr("app.main._run_daily_scans", fake_scheduler)
    app = create_app(
        photo_root=photo_root,
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=False,
    )

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert scheduled_schedules == [
            (datetime_time(3, 15), DailyScanSchedule.WEEKLY)
        ]


def test_daily_scheduler_is_disabled_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    monkeypatch.delenv("AUTO_SCAN_ENABLED", raising=False)
    monkeypatch.setenv("AUTO_SCAN_TIME", "03:15")
    scheduler_started = False

    async def fake_scheduler(
        _scan_manager: object,
        _scheduled_time: datetime_time,
        _schedule: DailyScanSchedule,
    ) -> None:
        nonlocal scheduler_started
        scheduler_started = True

    monkeypatch.setattr("app.main._run_daily_scans", fake_scheduler)
    app = create_app(
        photo_root=photo_root,
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=False,
    )

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert not scheduler_started


def create_test_app(tmp_path: Path, photo_root: Path):
    return create_app(
        photo_root=photo_root,
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=False,
    )


def test_manual_scan_returns_image_duplicate_results(tmp_path: Path) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    (photo_root / "one.png").write_bytes(image_bytes())
    (photo_root / "two.png").write_bytes(image_bytes())
    (photo_root / "not-an-image.txt").write_text("same bytes are not enough")
    database_path = tmp_path / "config" / "test.sqlite3"
    app = create_app(
        photo_root=photo_root,
        database_path=database_path,
        scan_on_startup=False,
    )

    with TestClient(app) as client:
        response = client.post("/api/scans")
        assert response.status_code == 202
        scan_id = response.json()["scan"]["id"]
        scan = wait_for_scan(client)

        assert scan["status"] == "completed"
        latest = client.get("/api/scans/latest")
        assert latest.headers["cache-control"] == "no-store"
        assert scan["files_scanned"] == 2
        assert scan["duplicate_files"] == 1
        groups = client.get(f"/api/scans/{scan_id}/duplicates")
        assert groups.status_code == 200
        assert len(groups.json()["groups"]) == 1
        files = groups.json()["groups"][0]["files"]
        assert len(files) == 2
        assert files[0]["image_format"] == "PNG"
        assert files[0]["width"] == 8
        assert files[0]["height"] == 6
        assert files[0]["capture_date"] is None
        assert files[0]["keywords"] == []
        assert files[0]["latitude"] is None
        assert files[0]["longitude"] is None

        preview = client.get(
            f"/api/scans/{scan_id}/files/{files[0]['id']}/preview"
        )
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/jpeg"
        assert Image.open(BytesIO(preview.content)).size == (8, 6)

    restarted_app = create_app(
        photo_root=photo_root,
        database_path=database_path,
        scan_on_startup=False,
    )
    with TestClient(restarted_app) as client:
        client.post("/api/scans")
        repeated_scan = wait_for_scan(client)

    assert repeated_scan["status"] == "completed"
    assert repeated_scan["files_hashed"] == 0
    assert repeated_scan["files_reused"] == 2


def test_running_scan_exposes_live_results_and_safe_previews(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    content = image_bytes()
    (photo_root / "one.png").write_bytes(content)
    (photo_root / "two.png").write_bytes(content)
    (photo_root / "original.png").write_bytes(patterned_image_bytes())
    (photo_root / "recompressed.jpg").write_bytes(
        patterned_image_bytes("JPEG", brightness=0.97, variant=True)
    )
    app = create_test_app(tmp_path, photo_root)
    partial_ready = threading.Event()
    resume_scan = threading.Event()
    original_scan = scan_directory

    def delayed_scan(
        root: Path,
        progress: Callable[[str, int, int, int, int], None] | None,
        previous_files: Mapping[str, ScannedFile] | None,
        partial_results: Callable[
            [tuple[DuplicateGroup, ...], tuple[SimilarGroup, ...]],
            None,
        ],
    ) -> ScanResult:
        def capture_partial(
            groups: tuple[DuplicateGroup, ...],
            similar_groups: tuple[SimilarGroup, ...],
        ) -> None:
            partial_results(groups, similar_groups)
            if groups and similar_groups and not partial_ready.is_set():
                partial_ready.set()
                if not resume_scan.wait(timeout=5):
                    raise TimeoutError("Test did not resume the scan.")

        return original_scan(
            root,
            progress=progress,
            previous_files=previous_files,
            partial_results=capture_partial,
        )

    monkeypatch.setattr("app.main.scan_directory", delayed_scan)

    with TestClient(app) as client:
        try:
            started = client.post("/api/scans")
            scan_id = started.json()["scan"]["id"]
            assert partial_ready.wait(timeout=5)

            response = client.get(f"/api/scans/{scan_id}/live")
            assert response.status_code == 200
            groups = response.json()["groups"]
            assert len(groups) == 1
            assert len(response.json()["similar_groups"]) == 1
            files = groups[0]["files"]
            assert len(files) == 2
            assert "id" not in files[0]

            preview = client.get(
                f"/api/scans/{scan_id}/live/files/preview",
                params={"path": files[0]["path"]},
            )
            assert preview.status_code == 200
            assert preview.headers["cache-control"] == "no-store"
            assert Image.open(BytesIO(preview.content)).size == (8, 6)

            outside_match = client.get(
                f"/api/scans/{scan_id}/live/files/preview",
                params={"path": "unmatched.png"},
            )
            assert outside_match.status_code == 404

            live_delete = client.delete(f"/api/scans/{scan_id}/files/1")
            assert live_delete.status_code == 409
        finally:
            resume_scan.set()

        completed = wait_for_scan(client)
        assert completed["status"] == "completed"
        assert client.get(f"/api/scans/{scan_id}/live").status_code == 404


def test_duplicate_endpoint_returns_embedded_exif_metadata(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    content = image_bytes_with_exif_metadata()
    (photo_root / "one.jpg").write_bytes(content)
    (photo_root / "two.jpg").write_bytes(content)
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        scan = wait_for_scan(client)
        groups = client.get(
            f"/api/scans/{scan['id']}/duplicates"
        ).json()["groups"]

    files = groups[0]["files"]
    assert files[0]["capture_date"] == "2024:05:06 07:08:09"
    assert files[0]["keywords"] == ["family", "beach"]
    assert files[0]["latitude"] == pytest.approx(12.5)
    assert files[0]["longitude"] == pytest.approx(45.2583333333)


def test_similar_photo_api_filter_and_confirmed_delete(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    (photo_root / "original.png").write_bytes(patterned_image_bytes())
    (photo_root / "recompressed.jpg").write_bytes(
        patterned_image_bytes("JPEG", brightness=0.97, variant=True)
    )
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        scan = wait_for_scan(client)
        assert scan["status"] == "completed"
        assert client.get(
            f"/api/scans/{scan['id']}/duplicates"
        ).json()["groups"] == []

        similar_response = client.get(
            f"/api/scans/{scan['id']}/similar?minimum_similarity=75"
        )
        assert similar_response.status_code == 200
        similar_data = similar_response.json()
        groups = similar_data["groups"]
        assert similar_data["page"] == 1
        assert similar_data["page_size"] == 10
        assert similar_data["total_groups"] == 1
        assert similar_data["total_pages"] == 1
        assert len(groups) == 1
        group = groups[0]
        assert 75 <= group["similarity"] < 100

        empty_page = client.get(
            f"/api/scans/{scan['id']}/similar?minimum_similarity=75&page=2"
        )
        assert empty_page.json()["groups"] == []
        assert empty_page.json()["total_groups"] == 1

        too_high = client.get(
            f"/api/scans/{scan['id']}/similar"
            f"?minimum_similarity={group['similarity'] + 0.1}"
        )
        assert too_high.json()["groups"] == []
        assert too_high.json()["total_groups"] == 0

        invalid_page = client.get(
            f"/api/scans/{scan['id']}/similar?minimum_similarity=75&page=0"
        )
        assert invalid_page.status_code == 422

        file_id = group["files"][0]["id"]
        delete_response = client.delete(
            f"/api/scans/{scan['id']}/files/{file_id}"
        )
        assert delete_response.status_code == 200
        empty_after_delete = client.get(
            f"/api/scans/{scan['id']}/similar?minimum_similarity=75"
        ).json()
        assert empty_after_delete["groups"] == []
        assert empty_after_delete["total_groups"] == 0

    assert not (photo_root / group["files"][0]["path"]).exists()


def test_incremental_scan_refreshes_added_and_removed_images(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    content = image_bytes()
    first_path = photo_root / "one.png"
    second_path = photo_root / "two.png"
    first_path.write_bytes(content)
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        first_scan = wait_for_scan(client)
        assert first_scan["duplicate_groups"] == 0

        second_path.write_bytes(content)
        client.post("/api/scans")
        second_scan = wait_for_scan(client)
        assert second_scan["files_hashed"] == 2
        assert second_scan["duplicate_groups"] == 1

        second_path.unlink()
        client.post("/api/scans")
        third_scan = wait_for_scan(client)
        groups = client.get(
            f"/api/scans/{third_scan['id']}/duplicates"
        ).json()["groups"]

    assert third_scan["duplicate_groups"] == 0
    assert groups == []
    assert set(app.state.database.file_catalog(photo_root)) == {"one.png"}


def test_home_page_has_github_repository_link_in_footer(tmp_path: Path) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    app = create_app(
        photo_root=photo_root,
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=False,
    )

    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert 'href="https://github.com/derekpurdy/random-photo-tool"' in response.text
    assert 'aria-label="View Random Photo Tool on GitHub"' in response.text
    assert 'width="16"' in response.text
    assert 'height="16"' in response.text
    assert 'id="identical-filter"' in response.text
    assert 'id="similar-filter"' in response.text
    assert 'id="similarity-threshold"' in response.text
    assert 'id="similar-pagination"' in response.text
    assert 'id="previous-similar-page"' in response.text
    assert 'id="next-similar-page"' in response.text


def test_startup_uses_container_local_directory_when_default_mount_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_photo_root = tmp_path / "mounted-photos"
    local_photo_root = tmp_path / "container-photos"
    monkeypatch.setattr("app.main.DEFAULT_PHOTO_ROOT", missing_photo_root)
    monkeypatch.setattr("app.main.CONTAINER_LOCAL_PHOTO_ROOT", local_photo_root)
    monkeypatch.setenv("PHOTO_ROOT", str(missing_photo_root))
    app = create_app(
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=True,
    )

    with TestClient(app) as client:
        scan = wait_for_scan(client)

    assert local_photo_root.is_dir()
    assert scan["status"] == "completed"
    assert scan["files_scanned"] == 0


def test_missing_custom_photo_root_still_fails_scan(tmp_path: Path) -> None:
    app = create_app(
        photo_root=tmp_path / "custom-photos",
        database_path=tmp_path / "config" / "test.sqlite3",
        scan_on_startup=True,
    )

    with TestClient(app) as client:
        scan = wait_for_scan(client)

    assert scan["status"] == "failed"
    assert "Photo directory does not exist" in scan["error_message"]


def test_changed_photo_mount_clears_previous_scan_results(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    database_path = tmp_path / "config" / "test.sqlite3"
    first_app = create_app(
        photo_root=photo_root,
        database_path=database_path,
        scan_on_startup=True,
    )

    with TestClient(first_app) as client:
        scan = wait_for_scan(client)
        assert scan["status"] == "completed"

    photo_root.rename(tmp_path / "old-photos")
    photo_root.mkdir()
    second_app = create_app(
        photo_root=photo_root,
        database_path=database_path,
        scan_on_startup=False,
    )

    with TestClient(second_app) as client:
        assert client.get("/api/scans/latest").json()["scan"] is None


def test_delete_removes_only_selected_duplicate_and_updates_results(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    first = photo_root / "one.png"
    second = photo_root / "two.png"
    content = image_bytes()
    first.write_bytes(content)
    second.write_bytes(content)
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        scan = wait_for_scan(client)
        scan_id = scan["id"]
        groups = client.get(f"/api/scans/{scan_id}/duplicates").json()["groups"]
        file_to_delete = groups[0]["files"][0]

        response = client.delete(
            f"/api/scans/{scan_id}/files/{file_to_delete['id']}"
        )

        assert response.status_code == 200
        assert response.json()["deleted"] is True
        assert not (photo_root / file_to_delete["path"]).exists()
        assert first.exists() or second.exists()
        assert response.json()["scan"]["duplicate_groups"] == 0
        assert client.get(
            f"/api/scans/{scan_id}/duplicates"
        ).json()["groups"] == []

        repeated_delete = client.delete(
            f"/api/scans/{scan_id}/files/{file_to_delete['id']}"
        )
        assert repeated_delete.status_code == 404


def test_delete_refuses_image_changed_after_scan(tmp_path: Path) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    first = photo_root / "one.png"
    second = photo_root / "two.png"
    first.write_bytes(image_bytes((12, 34, 56)))
    second.write_bytes(image_bytes((12, 34, 56)))
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        scan = wait_for_scan(client)
        scan_id = scan["id"]
        groups = client.get(f"/api/scans/{scan_id}/duplicates").json()["groups"]
        file_to_delete = groups[0]["files"][0]
        changed_path = photo_root / file_to_delete["path"]
        original_stat = changed_path.stat()
        changed_path.write_bytes(image_bytes((65, 43, 21)))
        os.utime(
            changed_path,
            ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
        )
        assert changed_path.stat().st_size == file_to_delete["size_bytes"]

        response = client.delete(
            f"/api/scans/{scan_id}/files/{file_to_delete['id']}"
        )

        assert response.status_code == 409
        assert "contents changed after the scan" in response.json()["detail"]
        assert changed_path.exists()


def test_delete_refuses_symlink_replacement_outside_photo_root(
    tmp_path: Path,
) -> None:
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    first = photo_root / "one.png"
    second = photo_root / "two.png"
    content = image_bytes()
    first.write_bytes(content)
    second.write_bytes(content)
    outside_file = tmp_path / "outside.png"
    outside_file.write_bytes(content)
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        client.post("/api/scans")
        scan = wait_for_scan(client)
        scan_id = scan["id"]
        groups = client.get(f"/api/scans/{scan_id}/duplicates").json()["groups"]
        file_to_delete = next(
            file for file in groups[0]["files"] if file["path"] == "one.png"
        )
        first.unlink()
        first.symlink_to(outside_file)

        response = client.delete(
            f"/api/scans/{scan_id}/files/{file_to_delete['id']}"
        )

        assert response.status_code == 409
        assert outside_file.exists()
