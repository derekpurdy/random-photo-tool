## Random Photo Tool

[![Build status][ci-badge]][ci-workflow]

[ci-badge]: https://github.com/derekpurdy/random-photo-tool/actions/workflows/ci.yml/badge.svg
[ci-workflow]: https://github.com/derekpurdy/random-photo-tool/actions/workflows/ci.yml

A small web app that scans a mounted photo directory and reports duplicate
images. It compares file sizes first, then calculates SHA-256 hashes for
same-size image candidates. It can permanently delete a selected duplicate
after confirmation. The scan is recursive and compares images across the
entire mounted directory, including files in different nested folders.
It also finds visually similar near-duplicates using perceptual hashes; those
matches include a percentage score and require review before deletion.

![Photo duplicate comparison with metadata](./docs/images/duplicate-comparison.png)

*Shown with synthetic sample photos.*

Image formats are detected from file contents using Pillow, with HEIF/HEIC
support enabled through `pillow-heif`.

### Features

- Recursive scan of image files across all folders under `/media/photos`
- Scan automatically on startup and manually from the web page
- Duplicate groups based on matching file size and SHA-256 checksum
- Similar-image pairs scored with perceptual hashes and filterable from
  75% to 100% similarity (85% by default)
- Similar-image results loaded 10 matches per page
- Incremental rescans that reuse cached metadata and hashes for unchanged
  images
- Image previews and details including format, dimensions, path, size,
  modified time, EXIF capture date, embedded keywords, and GPS coordinates
- Explicitly confirmed removal of a selected duplicate image
- Explicitly confirmed removal of a selected image from a similar pair
- Progress, scan summaries, and warnings for unreadable or changing files
- Completed scan summaries show cached SHA-256 hashes reused and new hash
  attempts
- Live identical and similar-match previews while a scan is running; deletion
  remains available only after the scan completes
- SQLite-backed scan status and results stored in the local `config/` directory
- Container-local `/data/photos` fallback when the default photo mount is
  absent
- Footer link to the project repository on GitHub
- Web port bound to localhost by default
- Timestamped application, request, and startup-cleanup logs in Docker output,
  using container local time

### Quick start with Docker Compose

1. Copy `.env.example` to `.env`.
2. Set `PUID` and `PGID` to an account that can write to `config/` and, when
   using the photo-mount overlay, the host photo directory.
3. Build and start the app:

   ```sh
   docker compose up --build -d
   ```

4. Open <http://127.0.0.1:8000>.

By default, no photo directory is mounted; the app scans its container-local
`/data/photos` directory. This fallback is not persistent across container
replacement unless you mount storage for it. To scan a host photo directory,
set `PHOTO_SOURCE` in `.env` and start with the photo-mount overlay:

```sh
docker compose -f compose.yaml -f compose.photos.yaml up --build -d
```

### Configuration variables

| Variable | Default | Description |
| --- | --- | --- |
| `PHOTO_SOURCE` | Not set | Host photo directory to mount at `/media/photos` when using `compose.photos.yaml`; required by that overlay. |
| `APP_PORT` | `8000` | Host port for the web interface. |
| `PUID` | `1000` | User ID used when building the container image; should be able to write to `config/` and the photo directory when mounted. |
| `PGID` | `1000` | Group ID used when building the container image. |
| `SCAN_ON_STARTUP` | `true` | Run a scan when the app starts. |
| `AUTO_SCAN_ENABLED` | `false` | Enable automatic scheduled scans. |
| `AUTO_SCAN_SCHEDULE` | `@daily` | Schedule frequency: `@daily` or `@weekly` (every Sunday). |
| `AUTO_SCAN_TIME` | `02:00` | Scheduled scan time in 24-hour `HH:MM` format, in the container timezone. |
| `TZ` | `Etc/UTC` | Container timezone used by scheduled scans; use an IANA timezone such as `America/Toronto`. |
| `PHOTO_ROOT` | `/media/photos` | Container directory to scan. Compose sets this; if the default mount is absent, the app uses `/data/photos`. |
| `DATABASE_PATH` | `/config/random-photo-tool.sqlite3` | SQLite database location. Compose sets this path under the persistent `/config` mount. |

Compose maps `PUID` and `PGID` to the Docker build arguments `APP_UID` and
`APP_GID`, respectively.

The app scans on startup by default. Click **Scan photos** to run another
scan. Matching images appear in the results as they are found. Set
`SCAN_ON_STARTUP=false` in `.env` to disable the startup scan.
Scan data is stored in `config/random-photo-tool.sqlite3`.
If live results close during a poll, the page immediately rechecks scan status
and loads the completed results.

Comparison cards show an image's capture date from EXIF, embedded keywords
from EXIF, IPTC, and XMP metadata, and GPS coordinates when present. Missing
metadata is shown as **Not recorded**. Coordinates are displayed directly;
the app does not reverse-geocode locations.

Select **Identical** or **Similar** above the results. Similar matches use a
perceptual hash based on image appearance, with a match score calculated from
the number of matching hash bits. The minimum score can be adjusted from 75%
to 100%; the initial threshold is 85%. This finds visually similar versions
such as resized or recompressed images, not different photos that depict the
same subject. Similarity is approximate, so review each pair carefully before
using the confirmed delete action. Results are paged 10 matches at a time, and
the next or previous page loads only that page's matches.

The first scan after upgrading builds a catalog of all readable images.
It also computes a perceptual hash for each readable image; later scans reuse
these hashes for unchanged files. Subsequent scans still walk the directories
to detect additions and removals, but skip reopening unchanged images and
reuse cached metadata and cryptographic hashes. Cache validity uses the file's
device, inode, size, modification time, and change time. As with any stat-based
cache, content changes that preserve all of those values may not be detected
until the file's signature changes.

If a scan is already running at the scheduled time, the scheduled scan starts
after it finishes.

At startup, the app compares the resolved photo-root path and its filesystem
device/inode with the saved identity. If they differ, it clears the old scan
records before scanning the new source. Existing databases without a saved
identity are adopted on first startup without clearing their scan records.

With the photo-mount overlay, the host photo directory is mounted read-write
so confirmed duplicate images can be removed. The app does not change files
during a scan. Deletion is permanent and should only be enabled for photo
directories you intend to manage. To expose the web app on another interface,
change the host binding in `compose.yaml` and configure suitable network
access controls first.

### Unraid

The Unraid template is available at
[templates/random-photo-tool.xml](./templates/random-photo-tool.xml).
It optionally maps the photo library to `/media/photos`, persists the
database under `/config`, and runs as Unraid's common `nobody:users` IDs
(`99:100`). If no photo path is configured, the app uses `/data/photos`
inside the container. Adjust the host paths and permissions to match your
shares. The photo path must be writable for confirmed deletions.
Scheduled scans can be enabled with `AUTO_SCAN_ENABLED` and configured using
`AUTO_SCAN_SCHEDULE`, `AUTO_SCAN_TIME`, and the `TZ` timezone variable.

The GHCR package must be public for Unraid to pull it without registry
credentials. If it remains private, configure GHCR authentication in Unraid.

### Local development

Python 3.12 or newer is required.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
PHOTO_ROOT=/path/to/photos DATABASE_PATH=./config/app.sqlite3 \
  uvicorn app.main:app --reload
```

The server listens on `http://127.0.0.1:8000` during local development.

### Tests

```sh
python -m pytest
```

GitHub Actions runs the test suite on Python 3.12 and 3.13. Pull requests
build the Docker image without publishing it. Every branch push builds and
publishes the image to `ghcr.io/derekpurdy/random-photo-tool`, tagged with the
branch name and full commit SHA. Pushes to the default branch also update
`latest`.

The package's visibility is controlled by its GitHub Container Registry
settings. For example, pull the latest default-branch image with:

```sh
docker pull ghcr.io/derekpurdy/random-photo-tool:latest
```

### API

- `GET /api/scans/latest` returns the latest scan status and summary.
- `POST /api/scans` starts a scan, or returns `409` if one is already running.
- `GET /api/scans/{scan_id}/duplicates` returns duplicate groups and per-file
  capture dates, embedded keywords, and GPS coordinates when available.
- `GET /api/scans/{scan_id}/similar` returns up to 10 similar matches per page;
  `minimum_similarity` and `page` select the score threshold and page. The
  response includes the total match and page counts.
- `GET /api/scans/{scan_id}/live` returns partial duplicate and similar groups
  while the scan is running.
- `GET /api/scans/{scan_id}/live/files/preview?path={relative_path}` serves a
  preview only when that path belongs to a current live match.
- `GET /api/scans/{scan_id}/issues` returns paths that could not be checked.
- `GET /api/scans/{scan_id}/files/{file_id}/preview` serves a generated preview
  for an image in a duplicate group.
- `DELETE /api/scans/{scan_id}/files/{file_id}` permanently deletes a file
  after verifying it still matches the completed scan.
- `GET /healthz` is a basic health check.
