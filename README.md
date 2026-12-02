## Random Photo Tool

A small web app that scans a mounted photo directory and reports duplicate
images. It compares file sizes first, then calculates SHA-256 hashes for
same-size image candidates. It can permanently delete a selected duplicate
after confirmation. The scan is recursive and compares images across the
entire mounted directory, including files in different nested folders.

Image formats are detected from file contents using Pillow, with HEIF/HEIC
support enabled through `pillow-heif`.

### Features

- Recursive scan of image files across all folders under `/media/photos`
- Scan automatically on startup and manually from the web page
- Duplicate groups based on matching file size and SHA-256 checksum
- Image previews and details including format, dimensions, path, size, and
  modified time
- Explicitly confirmed removal of a selected duplicate image
- Progress, scan summaries, and warnings for unreadable or changing files
- SQLite-backed scan status and results stored in the local `config/` directory
- Web port bound to localhost by default

### Quick start with Docker Compose

1. Copy `.env.example` to `.env`.
2. Set `PHOTO_SOURCE` in `.env` to the host directory containing your photos.
3. Set `PUID` and `PGID` to an account that can read and write the photo
   directory and the `config/` directory.
4. Build and start the app:

   ```sh
   docker compose up --build -d
   ```

5. Open <http://127.0.0.1:8000>.

The app scans on startup by default. Click **Scan photos** to run another
scan. Set `SCAN_ON_STARTUP=false` in `.env` to disable the startup scan.
Scan data is stored in `config/random-photo-tool.sqlite3`.

The photo directory is mounted read-write so confirmed duplicate images can
be removed. The app does not change files during a scan. Deletion is
permanent and should only be enabled for photo directories you intend to
manage. To expose the web app on another interface, change the host binding
in `compose.yaml` and configure suitable network access controls first.

### Unraid

The Unraid template is available at
[templates/random-photo-tool.xml](./templates/random-photo-tool.xml).
It maps the photo library to `/media/photos`, persists the database under
`/config`, and runs as Unraid's common `nobody:users` IDs (`99:100`). Adjust
the host paths and permissions to match your shares. The photo path must be
writable for confirmed deletions.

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
- `GET /api/scans/{scan_id}/duplicates` returns duplicate groups.
- `GET /api/scans/{scan_id}/issues` returns paths that could not be checked.
- `GET /api/scans/{scan_id}/files/{file_id}/preview` serves a generated preview
  for an image in a duplicate group.
- `DELETE /api/scans/{scan_id}/files/{file_id}` permanently deletes a file
  after verifying it still matches the completed scan.
- `GET /healthz` is a basic health check.
