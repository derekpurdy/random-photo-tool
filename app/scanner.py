from __future__ import annotations

import hashlib
import os
import stat
import warnings
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from PIL import Image, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()


IMAGE_SUFFIXES = {
    ".avif",
    ".bmp",
    ".gif",
    ".heic",
    ".heif",
    ".ico",
    ".jfif",
    ".jpe",
    ".jpeg",
    ".jpg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
}


@dataclass(frozen=True)
class ScannedFile:
    path: str
    size_bytes: int
    modified_at: str
    absolute_path: Path
    device: int
    inode: int
    modified_ns: int
    image_format: str
    width: int
    height: int


@dataclass(frozen=True)
class DuplicateGroup:
    size_bytes: int
    sha256: str
    files: tuple[ScannedFile, ...]


@dataclass(frozen=True)
class ScanIssue:
    path: str
    message: str


@dataclass(frozen=True)
class ScanResult:
    files_scanned: int
    files_hashed: int
    candidate_files: int
    duplicate_groups: tuple[DuplicateGroup, ...]
    issues: tuple[ScanIssue, ...]


ProgressCallback = Callable[[str, int, int, int], None]


def scan_directory(
    root: Path,
    progress: ProgressCallback | None = None,
) -> ScanResult:
    """Find duplicate images across the recursive root by size and SHA-256."""
    root = root.resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Photo directory does not exist: {root}")

    issues: list[ScanIssue] = []
    files_by_size: dict[int, list[ScannedFile]] = defaultdict(list)
    files_scanned = 0

    def relative_path(path: str | os.PathLike[str]) -> str:
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            return str(path)

    def on_walk_error(error: OSError) -> None:
        issues.append(
            ScanIssue(
                path=relative_path(error.filename or root),
                message=error.strerror or str(error),
            )
        )

    for current_dir, directories, filenames in os.walk(
        root,
        topdown=True,
        followlinks=False,
        onerror=on_walk_error,
    ):
        current_path = Path(current_dir)
        directories[:] = sorted(
            name
            for name in directories
            if not (current_path / name).is_symlink()
        )

        for filename in sorted(filenames):
            path = current_path / filename
            try:
                metadata = path.stat(follow_symlinks=False)
            except OSError as error:
                issues.append(
                    ScanIssue(
                        path=relative_path(path),
                        message=error.strerror or str(error),
                    )
                )
                continue

            if not stat.S_ISREG(metadata.st_mode):
                continue

            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
                    with Image.open(path) as image:
                        image_format = image.format
                        width, height = image.size
                        image.verify()
            except UnidentifiedImageError as error:
                if path.suffix.lower() in IMAGE_SUFFIXES:
                    issues.append(
                        ScanIssue(
                            path=relative_path(path),
                            message=f"Could not read image: {error}",
                        )
                    )
                continue
            except (
                OSError,
                Image.DecompressionBombError,
                Image.DecompressionBombWarning,
            ) as error:
                issues.append(
                    ScanIssue(
                        path=relative_path(path),
                        message=f"Could not read image: {error}",
                    )
                )
                continue

            if image_format is None:
                continue

            try:
                current_metadata = path.stat(follow_symlinks=False)
            except OSError as error:
                issues.append(
                    ScanIssue(
                        path=relative_path(path),
                        message=error.strerror or str(error),
                    )
                )
                continue
            if (
                current_metadata.st_dev != metadata.st_dev
                or current_metadata.st_ino != metadata.st_ino
                or current_metadata.st_size != metadata.st_size
                or current_metadata.st_mtime_ns != metadata.st_mtime_ns
            ):
                issues.append(
                    ScanIssue(
                        path=relative_path(path),
                        message="File changed during scan; skipped.",
                    )
                )
                continue

            files_scanned += 1
            files_by_size[metadata.st_size].append(
                ScannedFile(
                    path=relative_path(path),
                    size_bytes=metadata.st_size,
                    modified_at=datetime.fromtimestamp(
                        metadata.st_mtime, timezone.utc
                    ).isoformat(),
                    absolute_path=path,
                    device=metadata.st_dev,
                    inode=metadata.st_ino,
                    modified_ns=metadata.st_mtime_ns,
                    image_format=image_format,
                    width=width,
                    height=height,
                )
            )
            if progress is not None and files_scanned % 100 == 0:
                progress("indexing", files_scanned, 0, 0)

    candidates = [
        file
        for same_size_files in files_by_size.values()
        if len(same_size_files) > 1
        for file in same_size_files
    ]
    candidates.sort(key=lambda file: file.path)
    candidate_files = len(candidates)
    files_hashed = 0
    files_by_hash: dict[tuple[int, str], list[ScannedFile]] = defaultdict(list)

    if progress is not None:
        progress("hashing", files_scanned, 0, candidate_files)

    for file in candidates:
        try:
            digest = _hash_stable_file(file)
        except (OSError, RuntimeError) as error:
            issues.append(
                ScanIssue(path=file.path, message=str(error))
            )
        else:
            files_by_hash[(file.size_bytes, digest)].append(file)
        files_hashed += 1
        if progress is not None:
            progress("hashing", files_scanned, files_hashed, candidate_files)

    duplicate_groups = tuple(
        DuplicateGroup(
            size_bytes=size,
            sha256=digest,
            files=tuple(sorted(files, key=lambda file: file.path)),
        )
        for (size, digest), files in sorted(files_by_hash.items())
        if len(files) > 1
    )
    return ScanResult(
        files_scanned=files_scanned,
        files_hashed=files_hashed,
        candidate_files=candidate_files,
        duplicate_groups=duplicate_groups,
        issues=tuple(issues),
    )


def _hash_stable_file(file: ScannedFile) -> str:
    digest = hashlib.sha256()
    with file.absolute_path.open("rb") as stream:
        _ensure_unchanged(file, os.fstat(stream.fileno()))
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        _ensure_unchanged(file, os.fstat(stream.fileno()))
    return digest.hexdigest()


def _ensure_unchanged(file: ScannedFile, metadata: os.stat_result) -> None:
    if (
        metadata.st_dev != file.device
        or metadata.st_ino != file.inode
        or metadata.st_size != file.size_bytes
        or metadata.st_mtime_ns != file.modified_ns
    ):
        raise RuntimeError("File changed during scan; skipped.")
