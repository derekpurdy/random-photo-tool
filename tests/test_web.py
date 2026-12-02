import os
import time
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import create_app


def image_bytes(color: tuple[int, int, int] = (12, 34, 56)) -> bytes:
    output = BytesIO()
    Image.new("RGB", (8, 6), color=color).save(output, format="PNG")
    return output.getvalue()


def wait_for_scan(client: TestClient) -> dict[str, object]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        scan = client.get("/api/scans/latest").json()["scan"]
        if scan["status"] != "running":
            return scan
        time.sleep(0.01)
    raise AssertionError("Scan did not finish in time.")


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
    app = create_test_app(tmp_path, photo_root)

    with TestClient(app) as client:
        response = client.post("/api/scans")
        assert response.status_code == 202
        scan_id = response.json()["scan"]["id"]
        scan = wait_for_scan(client)

        assert scan["status"] == "completed"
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

        preview = client.get(
            f"/api/scans/{scan_id}/files/{files[0]['id']}/preview"
        )
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/jpeg"
        assert Image.open(BytesIO(preview.content)).size == (8, 6)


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
