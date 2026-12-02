from __future__ import annotations

import hashlib
import math
import os
import stat
import struct
import warnings
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping
from xml.etree import ElementTree

from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException
from PIL import (
    ExifTags,
    Image,
    ImageOps,
    IptcImagePlugin,
    UnidentifiedImageError,
)
from pillow_heif import register_heif_opener

register_heif_opener()

SIMILARITY_MINIMUM = 75
_DCT_SIZE = 32
_DCT_HASH_SIZE = 8
_DCT_BASIS = tuple(
    tuple(
        (math.sqrt(1 / _DCT_SIZE) if frequency == 0 else math.sqrt(2 / _DCT_SIZE))
        * math.cos(
            math.pi * (2 * sample + 1) * frequency / (2 * _DCT_SIZE)
        )
        for sample in range(_DCT_SIZE)
    )
    for frequency in range(_DCT_HASH_SIZE)
)
_MAX_SIMILAR_DISTANCE = (
    _DCT_HASH_SIZE**2 * (100 - SIMILARITY_MINIMUM) // 100
)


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
    capture_date: str | None
    keywords: tuple[str, ...]
    latitude: float | None
    longitude: float | None
    changed_ns: int
    sha256: str | None = None
    perceptual_hash: str | None = None


@dataclass(frozen=True)
class DuplicateGroup:
    size_bytes: int
    sha256: str
    files: tuple[ScannedFile, ...]


@dataclass(frozen=True)
class SimilarGroup:
    similarity: float
    files: tuple[ScannedFile, ScannedFile]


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
    files_reused: int = 0
    catalog_files: tuple[ScannedFile, ...] = ()
    observed_paths: tuple[str, ...] = ()
    walk_complete: bool = False
    similar_groups: tuple[SimilarGroup, ...] = ()


ProgressCallback = Callable[[str, int, int, int, int], None]
PartialResultsCallback = Callable[
    [tuple[DuplicateGroup, ...], tuple[SimilarGroup, ...]],
    None,
]


def scan_directory(
    root: Path,
    progress: ProgressCallback | None = None,
    previous_files: Mapping[str, ScannedFile] | None = None,
    partial_results: PartialResultsCallback | None = None,
) -> ScanResult:
    """Find identical and visually similar images across the recursive root."""
    root = root.resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Photo directory does not exist: {root}")

    issues: list[ScanIssue] = []
    files_by_path: dict[str, ScannedFile] = {}
    observed_paths: set[str] = set()
    files_scanned = 0
    files_hashed = 0
    files_reused = 0
    hashed_paths: set[str] = set()
    reused_paths: set[str] = set()
    perceptual_tree = _PerceptualHashTree()
    similar_pairs: dict[
        tuple[str, str],
        tuple[str, str, int],
    ] = {}
    live_similar_groups: dict[tuple[str, str], SimilarGroup] = {}
    live_identical_files: dict[
        tuple[int, str],
        dict[str, ScannedFile],
    ] = defaultdict(dict)
    walk_complete = True

    def relative_path(path: str | os.PathLike[str]) -> str:
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            return str(path)

    def on_walk_error(error: OSError) -> None:
        nonlocal walk_complete
        walk_complete = False
        issues.append(
            ScanIssue(
                path=relative_path(error.filename or root),
                message=error.strerror or str(error),
            )
        )

    def hash_for_live_match(file: ScannedFile) -> ScannedFile | None:
        nonlocal files_hashed, files_reused
        current = files_by_path.get(file.path)
        if current is None:
            return None
        if current.sha256 is not None:
            if (
                current.path not in hashed_paths
                and current.path not in reused_paths
            ):
                files_reused += 1
                reused_paths.add(current.path)
            return current
        try:
            digest = _hash_stable_file(current)
        except (OSError, RuntimeError) as error:
            issues.append(ScanIssue(path=current.path, message=str(error)))
            files_by_path.pop(current.path, None)
            for key, group in tuple(live_similar_groups.items()):
                if current.path in {item.path for item in group.files}:
                    del live_similar_groups[key]
                    similar_pairs.pop(key, None)
            for key, files in tuple(live_identical_files.items()):
                files.pop(current.path, None)
                if len(files) < 2:
                    del live_identical_files[key]
            return None
        current = replace(current, sha256=digest)
        files_by_path[current.path] = current
        files_hashed += 1
        hashed_paths.add(current.path)
        return current

    def emit_partial_results() -> None:
        if partial_results is None:
            return
        identical = tuple(
            DuplicateGroup(
                size_bytes=size,
                sha256=digest,
                files=tuple(
                    sorted(files.values(), key=lambda file: file.path)
                ),
            )
            for (size, digest), files in sorted(live_identical_files.items())
            if len(files) > 1
        )
        similar = tuple(
            sorted(
                live_similar_groups.values(),
                key=lambda group: (
                    -group.similarity,
                    group.files[0].path,
                    group.files[1].path,
                ),
            )
        )
        partial_results(identical, similar)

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
                walk_complete = False
                issues.append(
                    ScanIssue(
                        path=relative_path(path),
                        message=error.strerror or str(error),
                    )
                )
                continue

            relative = relative_path(path)
            if previous_files is not None and relative in previous_files:
                observed_paths.add(relative)
            if not stat.S_ISREG(metadata.st_mode):
                continue

            cached = (
                previous_files.get(relative)
                if previous_files is not None
                else None
            )
            cached_matches = (
                cached is not None
                and _matches_file_signature(cached, metadata)
            )
            if (
                cached_matches
                and cached is not None
                and cached.perceptual_hash is not None
            ):
                scanned_file = (
                    cached
                    if cached.absolute_path == path
                    else replace(cached, absolute_path=path)
                )
            else:
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter(
                            "error", Image.DecompressionBombWarning
                        )
                        with Image.open(path) as image:
                            image_format = image.format
                            width, height = image.size
                            image.verify()
                        with Image.open(path) as image:
                            try:
                                capture_date, keywords, latitude, longitude = (
                                    _extract_image_metadata(image)
                                )
                            except (
                                IndexError,
                                OSError,
                                SyntaxError,
                                TypeError,
                                ValueError,
                                ZeroDivisionError,
                                struct.error,
                            ) as error:
                                issues.append(
                                    ScanIssue(
                                        path=relative,
                                        message=(
                                            "Could not read image metadata: "
                                            f"{error}"
                                        ),
                                    )
                                )
                                capture_date, keywords = None, ()
                                latitude, longitude = None, None
                            try:
                                perceptual_hash = _perceptual_hash(image)
                            except (
                                OSError,
                                SyntaxError,
                                TypeError,
                                ValueError,
                                struct.error,
                            ) as error:
                                issues.append(
                                    ScanIssue(
                                        path=relative,
                                        message=(
                                            "Could not compute similarity "
                                            f"hash: {error}"
                                        ),
                                    )
                                )
                                perceptual_hash = ""
                except UnidentifiedImageError as error:
                    if path.suffix.lower() in IMAGE_SUFFIXES:
                        issues.append(
                            ScanIssue(
                                path=relative,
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
                            path=relative,
                            message=f"Could not read image: {error}",
                        )
                    )
                    continue

                if image_format is None:
                    continue

                scanned_file = ScannedFile(
                    path=relative,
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
                    capture_date=capture_date,
                    keywords=keywords,
                    latitude=latitude,
                    longitude=longitude,
                    changed_ns=metadata.st_ctime_ns,
                    sha256=(
                        cached.sha256
                        if cached_matches and cached is not None
                        else None
                    ),
                    perceptual_hash=perceptual_hash,
                )

            try:
                current_metadata = path.stat(follow_symlinks=False)
            except OSError as error:
                walk_complete = False
                issues.append(
                    ScanIssue(
                        path=relative,
                        message=error.strerror or str(error),
                    )
                )
                continue
            if not _matches_file_signature(scanned_file, current_metadata):
                issues.append(
                    ScanIssue(
                        path=relative,
                        message="File changed during scan; skipped.",
                    )
                )
                continue

            files_scanned += 1
            files_by_path[relative] = scanned_file
            if scanned_file.perceptual_hash:
                hash_value = int(scanned_file.perceptual_hash, 16)
                live_match_found = False
                for distance, previous in perceptual_tree.search(
                    hash_value,
                    _MAX_SIMILAR_DISTANCE,
                ):
                    previous_file = hash_for_live_match(previous)
                    current_file = hash_for_live_match(scanned_file)
                    if previous_file is None or current_file is None:
                        continue
                    if previous_file.sha256 == current_file.sha256:
                        key = (current_file.size_bytes, current_file.sha256)
                        live_identical_files[key][previous_file.path] = previous_file
                        live_identical_files[key][current_file.path] = current_file
                    else:
                        first, second = sorted(
                            (previous_file, current_file),
                            key=lambda file: file.path,
                        )
                        key = (first.path, second.path)
                        similar_pairs[key] = (
                            first.path,
                            second.path,
                            distance,
                        )
                        live_similar_groups[key] = SimilarGroup(
                            similarity=round(
                                (1 - distance / (_DCT_HASH_SIZE**2)) * 100,
                                1,
                            ),
                            files=(first, second),
                        )
                    live_match_found = True
                current_file = files_by_path.get(relative)
                if current_file is not None:
                    perceptual_tree.add(hash_value, current_file)
                if live_match_found:
                    emit_partial_results()
            if progress is not None and files_scanned % 100 == 0:
                progress(
                    "indexing",
                    files_scanned,
                    files_hashed,
                    files_reused,
                    len(hashed_paths | reused_paths),
                )

    files_by_size: dict[int, list[ScannedFile]] = defaultdict(list)
    for file in files_by_path.values():
        files_by_size[file.size_bytes].append(file)
    candidates = [
        file
        for same_size_files in files_by_size.values()
        if len(same_size_files) > 1
        for file in same_size_files
    ]
    candidates.sort(key=lambda file: file.path)
    candidate_paths = {file.path for file in candidates}
    candidate_files = len(candidate_paths | hashed_paths | reused_paths)
    files_by_hash: dict[tuple[int, str], list[ScannedFile]] = defaultdict(list)

    if progress is not None:
        progress(
            "hashing",
            files_scanned,
            files_hashed,
            files_reused,
            candidate_files,
        )

    for file in candidates:
        if file.sha256 is not None:
            digest = file.sha256
            if file.path not in hashed_paths and file.path not in reused_paths:
                files_reused += 1
                reused_paths.add(file.path)
        else:
            try:
                digest = _hash_stable_file(file)
            except (OSError, RuntimeError) as error:
                issues.append(ScanIssue(path=file.path, message=str(error)))
                digest = None
                files_by_path.pop(file.path, None)
            files_hashed += 1
            if digest is not None:
                file = replace(file, sha256=digest)
                files_by_path[file.path] = file
                hashed_paths.add(file.path)
        if digest is not None:
            files_by_hash[(file.size_bytes, digest)].append(file)
            if partial_results is not None and len(
                files_by_hash[(file.size_bytes, digest)]
            ) > 1:
                partial_results(
                    _duplicate_groups_from_hashes(files_by_hash),
                    tuple(live_similar_groups.values()),
                )
        if progress is not None:
            progress(
                "hashing",
                files_scanned,
                files_hashed,
                files_reused,
                candidate_files,
            )

    duplicate_groups = _duplicate_groups_from_hashes(files_by_hash)
    similar_groups = tuple(
        group
        for first_path, second_path, distance in similar_pairs.values()
        if (first := files_by_path.get(first_path)) is not None
        and (second := files_by_path.get(second_path)) is not None
        and first.sha256 is not None
        and second.sha256 is not None
        and first.sha256 != second.sha256
        for group in (
            SimilarGroup(
                similarity=round(
                    (1 - distance / (_DCT_HASH_SIZE**2)) * 100,
                    1,
                ),
                files=(first, second),
            ),
        )
    )
    if partial_results is not None:
        partial_results(duplicate_groups, similar_groups)
    return ScanResult(
        files_scanned=files_scanned,
        files_hashed=files_hashed,
        files_reused=files_reused,
        candidate_files=candidate_files,
        duplicate_groups=duplicate_groups,
        issues=tuple(issues),
        catalog_files=tuple(
            files_by_path[path] for path in sorted(files_by_path)
        ),
        observed_paths=tuple(sorted(observed_paths)),
        walk_complete=walk_complete,
        similar_groups=similar_groups,
    )


def _perceptual_hash(image: Image.Image) -> str:
    grayscale = (
        ImageOps.exif_transpose(image)
        .convert("L")
        .resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS)
    )
    pixels = grayscale.tobytes()
    if max(pixels) - min(pixels) <= 2:
        return ""

    row_coefficients = [
        [
            math.fsum(
                pixels[row * _DCT_SIZE + column] * _DCT_BASIS[frequency][column]
                for column in range(_DCT_SIZE)
            )
            for frequency in range(_DCT_HASH_SIZE)
        ]
        for row in range(_DCT_SIZE)
    ]
    coefficients = [
        math.fsum(
            row_coefficients[row][horizontal]
            * _DCT_BASIS[vertical][row]
            for row in range(_DCT_SIZE)
        )
        for vertical in range(_DCT_HASH_SIZE)
        for horizontal in range(_DCT_HASH_SIZE)
    ]
    median = sorted(coefficients)[len(coefficients) // 2]
    value = 0
    for coefficient in coefficients:
        value = (value << 1) | (coefficient > median)
    return f"{value:016x}"


class _PerceptualHashTree:
    def __init__(self) -> None:
        self._values: list[int] = []
        self._files: list[list[ScannedFile]] = []
        self._children: list[dict[int, int]] = []

    def add(self, value: int, file: ScannedFile) -> None:
        if not self._values:
            self._values.append(value)
            self._files.append([file])
            self._children.append({})
            return

        node_index = 0
        while True:
            distance = (self._values[node_index] ^ value).bit_count()
            if distance == 0:
                self._files[node_index].append(file)
                return
            child_index = self._children[node_index].get(distance)
            if child_index is None:
                child_index = len(self._values)
                self._children[node_index][distance] = child_index
                self._values.append(value)
                self._files.append([file])
                self._children.append({})
                return
            node_index = child_index

    def search(
        self,
        value: int,
        max_distance: int,
    ) -> list[tuple[int, ScannedFile]]:
        matches: list[tuple[int, ScannedFile]] = []
        if not self._values:
            return matches

        pending = [0]
        while pending:
            node_index = pending.pop()
            distance = (self._values[node_index] ^ value).bit_count()
            if distance <= max_distance:
                matches.extend(
                    (distance, file) for file in self._files[node_index]
                )
            minimum = distance - max_distance
            maximum = distance + max_distance
            pending.extend(
                child
                for edge, child in self._children[node_index].items()
                if minimum <= edge <= maximum
            )
        return matches


def _duplicate_groups_from_hashes(
    files_by_hash: Mapping[tuple[int, str], list[ScannedFile]],
) -> tuple[DuplicateGroup, ...]:
    return tuple(
        DuplicateGroup(
            size_bytes=size,
            sha256=digest,
            files=tuple(sorted(files, key=lambda file: file.path)),
        )
        for (size, digest), files in sorted(files_by_hash.items())
        if len(files) > 1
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
    if not _matches_file_signature(file, metadata):
        raise RuntimeError("File changed during scan; skipped.")


def _matches_file_signature(
    file: ScannedFile,
    metadata: os.stat_result,
) -> bool:
    return (
        file.device == metadata.st_dev
        and file.inode == metadata.st_ino
        and file.size_bytes == metadata.st_size
        and file.modified_ns == metadata.st_mtime_ns
        and file.changed_ns == metadata.st_ctime_ns
    )


def _extract_image_metadata(
    image: Image.Image,
) -> tuple[str | None, tuple[str, ...], float | None, float | None]:
    exif = image.getexif()
    capture_date = _extract_capture_date(exif)
    keywords = _extract_exif_keywords(exif)
    keywords.extend(_extract_iptc_keywords(image))
    keywords.extend(_extract_xmp_keywords(image))
    latitude, longitude = _extract_gps_coordinates(exif)

    unique_keywords: list[str] = []
    seen_keywords: set[str] = set()
    for keyword in keywords:
        normalized = keyword.strip()
        key = normalized.casefold()
        if normalized and key not in seen_keywords:
            unique_keywords.append(normalized)
            seen_keywords.add(key)

    return capture_date, tuple(unique_keywords), latitude, longitude


def _extract_capture_date(exif: Image.Exif) -> str | None:
    try:
        exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
    except (OSError, ValueError, struct.error):
        exif_ifd = {}

    capture_date = None
    for tag in (36867, 36868, 306):
        capture_date = _metadata_text(exif_ifd.get(tag)) or _metadata_text(
            exif.get(tag)
        )
        if capture_date:
            break
    if capture_date is None:
        return None

    offset = _metadata_text(exif_ifd.get(36881))
    if offset and len(offset) == 6 and offset[0] in "+-" and offset[3] == ":":
        return f"{capture_date} {offset}"
    return capture_date


def _extract_exif_keywords(exif: Image.Exif) -> list[str]:
    value = exif.get(40094)
    if isinstance(value, bytes):
        text = value.decode("utf-16le", errors="replace")
    else:
        text = _metadata_text(value) or ""
    return [keyword for keyword in text.strip("\x00").split(";")]


def _extract_iptc_keywords(image: Image.Image) -> list[str]:
    try:
        iptc = IptcImagePlugin.getiptcinfo(image) or {}
    except (IndexError, KeyError, OSError, SyntaxError, ValueError):
        return []

    value = iptc.get((2, 25), [])
    values = value if isinstance(value, list) else [value]
    encoding = "utf-8" if iptc.get((1, 90)) == b"\x1b%G" else "latin-1"
    keywords: list[str] = []
    for item in values:
        if isinstance(item, bytes):
            keywords.append(item.decode(encoding, errors="replace"))
        elif isinstance(item, str):
            keywords.append(item)
    return keywords


def _extract_xmp_keywords(image: Image.Image) -> list[str]:
    xmp_data = image.info.get("xmp")
    if not isinstance(xmp_data, bytes):
        return []
    try:
        xmp = SafeElementTree.fromstring(xmp_data.rstrip(b"\x00 "))
    except (DefusedXmlException, ElementTree.ParseError, OSError, ValueError):
        return []

    dc_subject = "{http://purl.org/dc/elements/1.1/}subject"
    rdf_item = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}li"
    return [
        item.text
        for subject in xmp.iter(dc_subject)
        for item in subject.iter(rdf_item)
        if item.text
    ]


def _extract_gps_coordinates(
    exif: Image.Exif,
) -> tuple[float | None, float | None]:
    try:
        gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    except (OSError, ValueError, struct.error):
        return None, None

    latitude = _coordinate(gps.get(2), gps.get(1), {"N": 1, "S": -1})
    longitude = _coordinate(gps.get(4), gps.get(3), {"E": 1, "W": -1})
    return latitude, longitude


def _coordinate(
    values: object,
    reference: object,
    directions: dict[str, int],
) -> float | None:
    reference_text = _metadata_text(reference)
    if reference_text not in directions or not isinstance(values, (tuple, list)):
        return None
    if len(values) != 3:
        return None

    try:
        degrees, minutes, seconds = (float(value) for value in values)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    if not all(math.isfinite(value) for value in (degrees, minutes, seconds)):
        return None
    if degrees < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        return None

    coordinate = degrees + minutes / 60 + seconds / 3600
    limit = 90 if reference_text in {"N", "S"} else 180
    if coordinate > limit:
        return None
    return coordinate * directions[reference_text]


def _metadata_text(value: object) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        text = value.strip().strip("\x00")
        return text or None
    return None
