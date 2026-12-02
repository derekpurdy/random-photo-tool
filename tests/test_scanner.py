from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

from app.scanner import scan_directory


def image_bytes(color: tuple[int, int, int], format: str = "PNG") -> bytes:
    output = BytesIO()
    Image.new("RGB", (4, 3), color=color).save(output, format=format)
    return output.getvalue()


def test_finds_identical_images_in_different_directories(tmp_path: Path) -> None:
    first = tmp_path / "2024" / "events" / "photo.png"
    second = tmp_path / "family" / "trips" / "copy.png"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    content = image_bytes((20, 40, 60))
    first.write_bytes(content)
    second.write_bytes(content)

    result = scan_directory(tmp_path)

    assert result.files_scanned == 2
    assert result.files_hashed == 2
    assert len(result.duplicate_groups) == 1
    assert {file.path for file in result.duplicate_groups[0].files} == {
        "2024/events/photo.png",
        "family/trips/copy.png",
    }
    assert result.duplicate_groups[0].files[0].width == 4
    assert result.duplicate_groups[0].files[0].height == 3


def test_does_not_group_different_images_with_the_same_size(
    tmp_path: Path,
) -> None:
    (tmp_path / "one.bmp").write_bytes(image_bytes((10, 20, 30), "BMP"))
    (tmp_path / "two.bmp").write_bytes(image_bytes((30, 20, 10), "BMP"))

    result = scan_directory(tmp_path)

    assert result.files_scanned == 2
    assert result.candidate_files == 2
    assert result.duplicate_groups == ()


def test_ignores_non_images_and_skips_symbolic_links(tmp_path: Path) -> None:
    content = image_bytes((1, 2, 3))
    (tmp_path / "one.png").write_bytes(content)
    (tmp_path / "two.png").write_bytes(content)
    (tmp_path / "one.txt").write_text("not an image")
    (tmp_path / "two.txt").write_text("not an image")
    target = tmp_path / "target.png"
    target.write_bytes(content)
    try:
        (tmp_path / "link.png").symlink_to(target)
    except OSError:
        pytest.skip("This platform does not allow creating symbolic links.")

    result = scan_directory(tmp_path)

    assert result.files_scanned == 3
    assert len(result.duplicate_groups) == 1
    assert {file.path for file in result.duplicate_groups[0].files} == {
        "one.png",
        "two.png",
        "target.png",
    }


def test_missing_photo_directory_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(NotADirectoryError, match="Photo directory"):
        scan_directory(tmp_path / "missing")
