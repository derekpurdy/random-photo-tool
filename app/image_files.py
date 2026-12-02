from __future__ import annotations

import hashlib
import io
import os
import stat
import warnings
from pathlib import Path, PurePosixPath

from PIL import Image, ImageOps


class ScannedFileChangedError(Exception):
    pass


def resolve_scanned_image(root: Path, relative_path: str) -> Path:
    try:
        root = root.resolve(strict=True)
    except OSError as error:
        raise ScannedFileChangedError(
            "The configured photo directory is no longer available."
        ) from error
    relative = PurePosixPath(relative_path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ScannedFileChangedError("The scanned file path is invalid.")

    candidate = root
    for index, part in enumerate(relative.parts):
        candidate = candidate / part
        try:
            metadata = candidate.lstat()
        except OSError as error:
            raise ScannedFileChangedError(
                "The file is no longer available; run a new scan."
            ) from error
        if stat.S_ISLNK(metadata.st_mode):
            raise ScannedFileChangedError(
                "The file path changed after the scan; run a new scan."
            )
        if index < len(relative.parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
            raise ScannedFileChangedError(
                "The file path changed after the scan; run a new scan."
            )

    try:
        candidate.resolve(strict=True).relative_to(root)
    except (OSError, ValueError) as error:
        raise ScannedFileChangedError(
            "The file is outside the configured photo directory."
        ) from error
    return candidate


def verify_scanned_image(
    path: Path,
    record: dict[str, object],
    verify_hash: bool = True,
) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise ScannedFileChangedError(
            "The file is no longer available; run a new scan."
        ) from error
    if not _matches_scan_metadata(metadata, record):
        raise ScannedFileChangedError(
            "The file changed after the scan; run a new scan before deleting it."
        )
    if not verify_hash:
        return

    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            if not _matches_scan_metadata(os.fstat(stream.fileno()), record):
                raise ScannedFileChangedError(
                    "The file changed after the scan; run a new scan before deleting it."
                )
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            if not _matches_scan_metadata(os.fstat(stream.fileno()), record):
                raise ScannedFileChangedError(
                    "The file changed during verification; run a new scan."
                )
    except OSError as error:
        raise ScannedFileChangedError(
            f"The file could not be checked: {error.strerror or error}."
        ) from error

    if digest.hexdigest() != record["sha256"]:
        raise ScannedFileChangedError(
            "The file contents changed after the scan; run a new scan before deleting it."
        )


def make_preview(path: Path) -> bytes:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as source:
                source.draft("RGB", (640, 480))
                image = ImageOps.exif_transpose(source)
                image.thumbnail((640, 480), Image.Resampling.LANCZOS)
                if image.mode != "RGB":
                    image = image.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=82, optimize=True)
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ScannedFileChangedError(
            "The image exceeds the safe preview size; run a new scan."
        ) from error
    return output.getvalue()


def _matches_scan_metadata(
    metadata: os.stat_result,
    record: dict[str, object],
) -> bool:
    return (
        stat.S_ISREG(metadata.st_mode)
        and metadata.st_dev == record["device"]
        and metadata.st_ino == record["inode"]
        and metadata.st_size == record["size_bytes"]
        and metadata.st_mtime_ns == record["modified_ns"]
        and (
            "changed_ns" not in record
            or metadata.st_ctime_ns == record["changed_ns"]
        )
    )
