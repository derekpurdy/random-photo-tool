from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

from app.scanner import scan_directory


def image_bytes(color: tuple[int, int, int], format: str = "PNG") -> bytes:
    output = BytesIO()
    Image.new("RGB", (4, 3), color=color).save(output, format=format)
    return output.getvalue()


def image_bytes_with_metadata() -> bytes:
    exif = Image.Exif()
    exif[34665] = {
        36867: "2024:05:06 07:08:09",
        36881: "+02:00",
    }
    exif[40094] = "beach;family".encode("utf-16le")
    exif[34853] = {
        1: "S",
        2: (72, 30, 0),
        3: "W",
        4: (120, 15, 30),
    }
    output = BytesIO()
    Image.new("RGB", (4, 3), color=(20, 40, 60)).save(
        output, format="JPEG", exif=exif
    )
    jpeg = output.getvalue()

    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<dc:subject><rdf:Bag><rdf:li>trip</rdf:li>"
        b"<rdf:li>family</rdf:li></rdf:Bag></dc:subject>"
        b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    xmp_payload = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
    xmp_segment = (
        b"\xff\xe1"
        + (len(xmp_payload) + 2).to_bytes(2, "big")
        + xmp_payload
    )

    iptc = b"\x1c\x02\x19\x00\x05beach"
    resource = b"8BIM\x04\x04\x00\x00" + len(iptc).to_bytes(4, "big") + iptc
    if len(iptc) % 2:
        resource += b"\x00"
    photoshop = b"Photoshop 3.0\x00" + resource
    iptc_segment = (
        b"\xff\xed" + (len(photoshop) + 2).to_bytes(2, "big") + photoshop
    )
    return jpeg[:2] + xmp_segment + iptc_segment + jpeg[2:]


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


def test_extracts_embedded_dates_keywords_and_gps(tmp_path: Path) -> None:
    content = image_bytes_with_metadata()
    (tmp_path / "one.jpg").write_bytes(content)
    (tmp_path / "two.jpg").write_bytes(content)

    result = scan_directory(tmp_path)

    assert len(result.duplicate_groups) == 1
    file = result.duplicate_groups[0].files[0]
    assert file.capture_date == "2024:05:06 07:08:09 +02:00"
    assert file.keywords == ("beach", "family", "trip")
    assert file.latitude == pytest.approx(-72.5)
    assert file.longitude == pytest.approx(-120.2583333333)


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
